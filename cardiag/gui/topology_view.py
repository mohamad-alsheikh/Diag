"""The Auto scan "Topology" picture: one box per system under an OBD box.

Positions and colours come from cardiag/topology.py; this file only draws
them on a Canvas and handles clicks (click selects, double-click opens).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..i18n import Translator
from ..quickscan import ScanSummary
from ..topology import COLORS, LEGEND, ROOT_COLORS, Layout, layout
from . import mil_icon

BG = "#f6f8fb"
LINE = "#94a3b8"
SELECT = "#0f172a"
GROUP_FG = "#334155"
FONT = ("Segoe UI", 9)
FONT_BOLD = ("Segoe UI", 9, "bold")


class TopologyView(ttk.Frame):
    def __init__(self, parent, tr: Translator, on_select=None, on_open=None, scale=1.0):
        super().__init__(parent)
        self.tr = tr
        self.scale = scale          # the text size from Settings
        self.on_select = on_select
        self.on_open = on_open
        self.summary = ScanSummary()
        self.titles: dict[str, str] = {}
        self.layout: Layout | None = None
        self.selected: str | None = None
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=1,
                                highlightbackground="#d9dee7")
        bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        side = "left" if tr.rtl else "right"
        bar.pack(side=side, fill="y")
        self.canvas.pack(side="right" if tr.rtl else "left", fill="both", expand=True)
        self.legend = self._build_legend(parent)
        self.canvas.bind("<Configure>", lambda e: self.redraw())
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Double-Button-1>", self._double)
        self.canvas.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(
            -1 if e.delta > 0 else 1, "units"))

    def _build_legend(self, parent) -> ttk.Frame:
        """Colour key under the picture (the same words as the List tab)."""
        legend = ttk.Frame(parent)
        side = "right" if self.tr.rtl else "left"
        for result in LEGEND:
            fill, border, _ = COLORS[result]
            item = ttk.Frame(legend)
            item.pack(side=side, padx=(0, 14) if not self.tr.rtl else (14, 0))
            swatch = tk.Canvas(item, width=14, height=14, highlightthickness=0, bg=BG)
            swatch.create_rectangle(1, 1, 13, 13, fill=fill, outline=border)
            swatch.pack(side=side, padx=4)
            ttk.Label(item, text=self.tr.ui(self.tr(f"summary.result.{result}")),
                      font=FONT).pack(side=side)
        return legend

    # ------------------------------------------------------------------ data
    def show(self, summary: ScanSummary, titles: dict[str, str]):
        self.summary, self.titles = summary, titles
        if self.selected and not any(r.key == self.selected for r in summary.rows):
            self.selected = None
        self.redraw()

    def select(self, key: str | None):
        self.selected = key
        self.redraw()

    # ------------------------------------------------------------------ drawing
    def redraw(self):
        c = self.canvas
        c.delete("all")
        width = max(c.winfo_width(), 300)
        self.layout = lay = layout(self.summary, width, self.tr.rtl, self.titles,
                                   self.tr("autoscan.root"), scale=self.scale)
        for link in lay.links:
            flat = [v for p in link.points for v in p]
            c.create_line(*flat, fill=LINE, width=2)
        r = lay.root
        fill, border, fg = ROOT_COLORS
        c.create_rectangle(r.x, r.y, r.x + r.w, r.y + r.h, fill=fill, outline=border, width=2)
        c.create_text(r.x + r.w / 2, r.y + r.h / 2, text=r.name, font=FONT_BOLD, fill=fg)
        for g in lay.groups:
            c.create_text(g.x, g.y + 8, text=self.tr.ui(g.title), anchor=g.anchor,
                          font=FONT_BOLD, fill=GROUP_FG)
        for n in lay.nodes:
            fill, border, fg = n.colors
            sel = n.key == self.selected
            c.create_rectangle(n.x, n.y, n.x + n.w, n.y + n.h, fill=fill,
                               outline=SELECT if sel else border, width=3 if sel else 1,
                               tags=("node", n.key))
            text = "\n".join(self.tr.ui(line) for line in n.lines)
            c.create_text(n.x + n.w / 2, n.y + n.h / 2, text=text, font=FONT, fill=fg,
                          justify="center", width=n.w - 8, tags=("node", n.key))
            if n.badge:
                bx = n.x + 4 if self.tr.rtl else n.x + n.w - 4
                c.create_oval(bx - 10, n.y - 10, bx + 10, n.y + 10, fill="#ffffff",
                              outline=border, width=2, tags=("node", n.key))
                c.create_text(bx, n.y, text=n.badge, font=FONT_BOLD, fill=border,
                              tags=("node", n.key))
            row = self.summary.row(n.key)
            if row is not None and row.mil_on:
                # the check-engine symbol on the corner away from the badge
                mx = (n.x + n.w - mil_icon.BADGE_W - 6) if self.tr.rtl else n.x + 6
                mil_icon.draw(c, mx, n.y - mil_icon.BADGE_H // 2, tags=("node", n.key, "mil"))
        c.configure(scrollregion=(0, 0, lay.width, lay.height))

    # ------------------------------------------------------------------ mouse
    def _node_at(self, event):
        if self.layout is None:
            return None
        return self.layout.hit(self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))

    def _click(self, event):
        node = self._node_at(event)
        if node is not None:
            self.select(node.key)
            if self.on_select:
                self.on_select(node.key)

    def _double(self, event):
        node = self._node_at(event)
        if node is not None and self.on_open:
            self.on_open(node.key)
