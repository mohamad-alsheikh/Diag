"""The Auto scan page of step 3: two views of the same list of control units.

  * Topology: every control unit as a coloured box under the OBD box.
  * List (gui/unit_list.py): one numbered line per control unit (full
    name, "Fault | 4", an arrow to open it), with its codes under it: code,
    description and type (stored, pending, permanent).

There is ONE list: a unit that answers OBD2 and the module scan (e.g. the
engine ECU) is one row with its codes merged (quickscan.build_summary). The
report uses the same rows, so the counts always match.

When the engine unit's check-engine light is on (after a Fault Scan), a
yellow engine symbol sits next to its name in both views (gui/mil_icon.py).

Top right: the total number of fault codes and the scan progress. A click
selects a unit; a double-click, the List's arrow or Enter System opens it. A unit opens on the Control units page
(gui/units_page.py), on its Fault codes; its Back returns here.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from ..quickscan import ScanSummary, SystemRow
from ..settings import font_factor
from .topology_view import TopologyView
from .unit_list import UnitList
from .widgets import MUTED

TOPOLOGY, LIST = "topology", "list"
FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")
WARNING_RED = "#b71c1c"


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
        style.configure("View.Toolbutton", font=("Segoe UI", 12, "bold"), padding=(22, 7))
        for key in (TOPOLOGY, LIST):
            ttk.Radiobutton(head, text=tr.ui(tr(f"autoscan.{key}")), value=key,
                            variable=self.view, style="View.Toolbutton",
                            command=self._switch).pack(side=s, padx=(0, 2))
        self.progress = ttk.Progressbar(head, length=180, maximum=1.0, mode="determinate")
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
                                     on_open=self.open_unit, scale=font_factor(app.settings))
        # the legend first, at the bottom: on a short window the picture shrinks, not it
        self.topology.legend.pack(side="bottom", anchor=app.anchor, pady=(4, 0))
        self.topology.pack(fill="both", expand=True)

        self.list_frame = ttk.Frame(body)
        self.list = UnitList(self.list_frame, tr, on_select=self._picked,
                             on_open=self.open_unit)
        self.list.pack(fill="both", expand=True)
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
        app, tr = self.app, self.tr
        keep = app.selected_system          # kept by the window, also across rebuilds
        self.rows = {r.key: r for r in summary.rows}
        self.list.show(summary.rows, tr("summary.no_systems"))
        self.topology.show(summary, {})
        self.total_var.set(tr.ui(tr("autoscan.dtcs", count=summary.total())) if scanned
                           else tr.ui(tr("summary.not_scanned_yet")))
        self.total_label.configure(foreground=WARNING_RED if summary.total() else "")
        self.select(keep if keep in self.rows else None)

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
        self.list.select(key)
        self.app.system_selected(key)

    def _picked(self, key: str):
        self.select(key)
