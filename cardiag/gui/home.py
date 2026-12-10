"""First screen: a search box and a grid of brand tiles (names only, no logos).

The brand list, the search filter and the tile positions come from
cardiag/brand_index.py; this file only draws them.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..brand_index import filter_brands, grid_columns, grid_positions
from ..i18n import Translator, rtl_marks

BG = "#f4f6fa"
TILE_BG = "#ffffff"
TILE_HOVER = "#eef4ff"
BORDER = "#d9dee7"
ACCENT = "#2563eb"
TEXT = "#111827"
MUTED = "#6b7280"
READY = "#15803d"
GENERIC_BG = "#1e3a5f"
GENERIC_HOVER = "#27497a"
GENERIC_SUB = "#c7d2e3"
AUTO_BG = "#0f766e"
AUTO_HOVER = "#0d9488"
AUTO_SUB = "#ccfbf1"
TILE_WIDTH = 176          # including the gap between tiles


class BrandTile(tk.Frame):
    """One brand: its name, the name in the other language, and a small note."""

    def __init__(self, parent, title: str, subtitle: str, badge: str, badge_color: str,
                 on_click, on_wheel, bg=TILE_BG, hover=TILE_HOVER, fg=TEXT, sub_fg=MUTED):
        super().__init__(parent, bg=bg, highlightthickness=1, highlightbackground=BORDER,
                         highlightcolor=ACCENT, cursor="hand2", takefocus=1)
        self.bg, self.hover = bg, hover
        self.labels = [
            tk.Label(self, text=rtl_marks(title), font=("Segoe UI Semibold", 13),
                     bg=bg, fg=fg, cursor="hand2"),
            tk.Label(self, text=rtl_marks(subtitle), font=("Segoe UI", 9),
                     bg=bg, fg=sub_fg, cursor="hand2"),
            tk.Label(self, text=rtl_marks(badge), font=("Segoe UI", 9, "bold"),
                     bg=bg, fg=badge_color, cursor="hand2"),
        ]
        pads = ((12, 0), (1, 0), (4, 10))
        for label, pady in zip(self.labels, pads):
            label.pack(fill="x", padx=10, pady=pady)
        for w in (self, *self.labels):
            w.bind("<Button-1>", lambda e: on_click())
            w.bind("<Enter>", lambda e: self._paint(True))
            w.bind("<Leave>", self._leave)
            w.bind("<MouseWheel>", on_wheel)
        self.bind("<Return>", lambda e: on_click())
        self.bind("<space>", lambda e: on_click())
        self.bind("<FocusIn>", lambda e: self._paint(True))
        self.bind("<FocusOut>", lambda e: self._paint(False))

    def _leave(self, event):
        # moving onto one of the tile's own labels is not leaving the tile
        under = self.winfo_containing(*self.winfo_pointerxy())
        if under is not self and under not in self.labels:
            self._paint(self.focus_get() is self)

    def _paint(self, hover: bool):
        color = self.hover if hover else self.bg
        self.configure(bg=color, highlightbackground=ACCENT if hover else BORDER)
        for label in self.labels:
            label.configure(bg=color)


class BrandHome(tk.Frame):
    """Search box on top, scrollable grid of tiles below. on_choose(entry)
    is called with a BrandEntry, or with None for the Generic OBD2 tile;
    on_auto() for the Auto Detect tile next to it."""

    def __init__(self, parent, tr: Translator, entries, on_choose, on_auto):
        super().__init__(parent, bg=BG)
        self.tr = tr
        self.entries = list(entries)
        self.on_choose = on_choose
        self.columns = 0
        rtl = tr.rtl
        start, end = ("right", "left") if rtl else ("left", "right")

        row = tk.Frame(self, bg=BG)
        row.pack(fill="x", padx=24, pady=(6, 10))
        tk.Label(row, text=tr.ui(tr("home.search")), font=("Segoe UI", 11),
                 bg=BG, fg=TEXT).pack(side=start)
        self.query = tk.StringVar()
        self.entry = tk.Entry(row, textvariable=self.query, font=("Segoe UI", 13),
                              justify="right" if rtl else "left", relief="solid", bd=1,
                              highlightthickness=1, highlightcolor=ACCENT,
                              highlightbackground=BORDER)
        self.entry.pack(side=start, fill="x", expand=True, padx=10, ipady=5)
        self.count_var = tk.StringVar()
        tk.Label(row, textvariable=self.count_var, font=("Segoe UI", 9),
                 bg=BG, fg=MUTED).pack(side=end)
        self.query.trace_add("write", lambda *_: self._layout(scroll_top=True))
        self.entry.bind("<Return>", lambda e: self._choose_first())

        area = tk.Frame(self, bg=BG)
        area.pack(fill="both", expand=True, padx=(18, 6) if not rtl else (6, 18), pady=(0, 10))
        self.canvas = tk.Canvas(area, bg=BG, highlightthickness=0)
        bar = ttk.Scrollbar(area, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side=end, fill="y")
        self.canvas.pack(side=start, fill="both", expand=True)
        self.grid_frame = tk.Frame(self.canvas, bg=BG)
        self.window = self.canvas.create_window(0, 0, window=self.grid_frame, anchor="nw")
        self.grid_frame.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._resized)
        for w in (self.canvas, self.grid_frame):
            w.bind("<MouseWheel>", self._wheel)

        self.generic_tile = BrandTile(
            self.grid_frame, tr("home.generic"), tr("home.generic_hint"), "", READY,
            lambda: self.on_choose(None), self._wheel, bg=GENERIC_BG, hover=GENERIC_HOVER,
            fg="#ffffff", sub_fg=GENERIC_SUB)
        self.auto_tile = BrandTile(
            self.grid_frame, tr("home.auto"), tr("home.auto_hint"), "", READY,
            on_auto, self._wheel, bg=AUTO_BG, hover=AUTO_HOVER, fg="#ffffff", sub_fg=AUTO_SUB)
        self.tiles = {}
        for e in self.entries:
            badge, color = ((tr("home.ready"), READY) if e.ready else (tr("home.obd_only"), MUTED))
            self.tiles[e.key] = BrandTile(self.grid_frame, e.name(tr.lang), e.other_name(tr.lang),
                                          badge, color, lambda e=e: self.on_choose(e), self._wheel)
        self.empty = tk.Label(self.grid_frame, text=tr.ui(tr("home.no_match")),
                              font=("Segoe UI", 11), bg=BG, fg=MUTED)
        self.entry.focus_set()

    # ---------------------------------------------------------------- layout
    def _resized(self, event):
        self.canvas.itemconfigure(self.window, width=event.width)
        cols = grid_columns(event.width, TILE_WIDTH)
        if cols != self.columns:
            self.columns = cols
            self._layout()

    def visible(self):
        return filter_brands(self.entries, self.query.get())

    def _layout(self, scroll_top: bool = False):
        if not self.columns:
            return
        shown = self.visible()
        for w in (self.generic_tile, self.auto_tile, self.empty, *self.tiles.values()):
            w.grid_forget()
        tiles = [self.generic_tile, self.auto_tile] + [self.tiles[e.key] for e in shown]
        for tile, (r, c) in zip(tiles, grid_positions(len(tiles), self.columns, self.tr.rtl)):
            tile.grid(row=r, column=c, padx=6, pady=6, sticky="nsew")
        for c in range(max(self.columns, 12)):
            self.grid_frame.columnconfigure(c, weight=1 if c < self.columns else 0,
                                            uniform="tile" if c < self.columns else "")
        if not shown:
            self.empty.grid(row=1, column=0, columnspan=self.columns, pady=20)
        self.count_var.set(self.tr.ui(self.tr("home.count", shown=len(shown),
                                              total=len(self.entries))))
        if scroll_top:
            self.canvas.yview_moveto(0)

    def _wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    # ---------------------------------------------------------------- actions
    def _choose_first(self):
        shown = self.visible()
        if self.query.get().strip() and shown:
            self.on_choose(shown[0])

    def clear_search(self):
        self.query.set("")
        self.entry.focus_set()
