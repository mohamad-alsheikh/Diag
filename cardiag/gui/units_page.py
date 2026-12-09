"""The Control units page of step 3.

  * Tiles: every control unit of the scan as a card, in the style of the
    brand tiles on the first screen. It is the same list as Auto scan
    (quickscan.build_summary): a unit that answers OBD2 and the module scan
    (e.g. the engine) is ONE tile.
  * A click on a tile (or opening a unit from Auto scan) shows that
    control unit: its own menu (ECU information, Trouble codes, Live data)
    in the main menu's place, and the section with a title bar. Trouble
    codes is a table: DTC, status (stored, pending, ...) and description.
    The buttons (Erase, Read, Search Google / YouTube, ESC) are in the
    window's footer. ESC returns to the tiles or to Auto scan.

The page only shows what was already read: opening a unit or one of its
sections sends nothing to the car. The window (gui/app.py) does the car
work: clearing the unit's codes and the OBD2 live data.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..brand_index import grid_columns, grid_positions
from ..presentation import (unit_info_sections, unit_list_codes, unit_status_text,
                            units_count_text)
from ..quickscan import SYS_FAULTS, SYS_NO_ANSWER, SYS_OK, ScanSummary, SystemRow
from ..topology import COLORS
from .home import ACCENT, BG, BORDER, MUTED, TEXT, TILE_BG, TILE_HOVER
from .side_menu import SideMenu
from .widgets import ScrollableFrame

FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")
TILE_WIDTH = 230          # including the gap between tiles
NAME_CHARS = 20           # characters per line of a unit name on a tile
INFO, CODES, LIVE = "info", "codes", "live"
SECTIONS = (INFO, CODES, LIVE)
UNITS, AUTO_SCAN = "units", "auto_scan"     # where Back returns to
TITLE_BG = "#e2e8f0"
DESC_CHARS = {False: 80, True: 64}   # per line, English / Arabic (wider letters)


def wrap_desc(text: str, tr) -> str:
    """A table cell has no wrapping of its own: break a long description
    into lines here (marked for Arabic by tr.ui)."""
    return tr.ui(text, DESC_CHARS[bool(tr.rtl)])


def status_color(result: str) -> str:
    """The unit's status colour for text on white (the Topology colours)."""
    return MUTED if result == SYS_NO_ANSWER else COLORS[result][1]


class UnitTile(tk.Frame):
    """One control unit: a coloured band with its status and code count (the
    Topology colours), then its name, large, and its address."""

    def __init__(self, parent, row: SystemRow, tr, on_click, on_wheel):
        super().__init__(parent, bg=TILE_BG, highlightthickness=1, highlightbackground=BORDER,
                         highlightcolor=ACCENT, cursor="hand2", takefocus=1)
        self.row = row
        fill, _, text_fg = COLORS[row.result]
        start = "right" if tr.rtl else "left"
        end = "left" if tr.rtl else "right"
        anchor = "e" if tr.rtl else "w"
        band = tk.Frame(self, bg=fill, cursor="hand2")
        band.pack(fill="x")
        self.status = tk.Label(band, text=tr.ui(tr(f"summary.result.{row.result}")),
                               font=FONT_BOLD, bg=fill, fg=text_fg, cursor="hand2")
        self.status.pack(side=start, padx=10, pady=4)
        count = "" if row.count is None else tr(
            "autoscan.unit_codes_one" if row.count == 1 else "autoscan.unit_codes", count=row.count)
        self.count = tk.Label(band, text=tr.ui(count), font=("Segoe UI", 11, "bold"),
                              bg=fill, fg=text_fg, cursor="hand2")
        self.count.pack(side=end, padx=10, pady=4)
        self.name = tk.Label(self, text=tr.ui(row.name, NAME_CHARS), font=("Segoe UI Semibold", 13),
                             bg=TILE_BG, fg=TEXT, anchor=anchor,
                             justify="right" if tr.rtl else "left", cursor="hand2")
        self.name.pack(fill="x", padx=12, pady=(10, 0))
        self.address = tk.Label(self, text=tr.ui(row.address), font=("Segoe UI", 9),
                                bg=TILE_BG, fg=MUTED, anchor=anchor, cursor="hand2")
        self.address.pack(fill="x", padx=12, pady=(2, 10))
        self.labels = [self.name, self.address]
        for w in (self, band, self.status, self.count, *self.labels):
            w.bind("<Button-1>", lambda e: on_click())
            w.bind("<Enter>", lambda e: self._paint(True))
            w.bind("<Leave>", self._leave)
            w.bind("<MouseWheel>", on_wheel)
        self.parts = (band, self.status, self.count, *self.labels)
        self.bind("<Return>", lambda e: on_click())
        self.bind("<space>", lambda e: on_click())
        self.bind("<FocusIn>", lambda e: self._paint(True))
        self.bind("<FocusOut>", lambda e: self._paint(False))

    def _leave(self, event):
        under = self.winfo_containing(*self.winfo_pointerxy())
        if under is not self and under not in self.parts:
            self._paint(self.focus_get() is self)

    def _paint(self, hover: bool):
        color = TILE_HOVER if hover else TILE_BG
        self.configure(bg=color, highlightbackground=ACCENT if hover else BORDER)
        for label in self.labels:
            label.configure(bg=color)


class UnitsPage(ttk.Frame):
    """Tiles, or one control unit with its three sections."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.tr = app.tr
        self.rows: dict[str, SystemRow] = {}
        self.order: list[str] = []
        self.tiles: dict[str, UnitTile] = {}
        self.columns = 0
        self.open_key: str | None = None
        self.section = CODES
        self.came_from = UNITS
        self._build_grid()
        self._build_unit()
        self.grid_view.pack(fill="both", expand=True)

    # ------------------------------------------------------------------ tiles
    def _build_grid(self):
        app, tr = self.app, self.tr
        s, e = app.start, app.end
        g = self.grid_view = tk.Frame(self, bg=BG)
        head = tk.Frame(g, bg=BG)
        head.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(head, text=tr.ui(tr("menu.units")), font=("Segoe UI Semibold", 16),
                 bg=BG, fg=TEXT).pack(side=s)
        self.count_var = tk.StringVar()
        tk.Label(head, textvariable=self.count_var, font=FONT, bg=BG, fg=MUTED).pack(
            side=e, padx=4)
        self.hint = tk.Label(g, text=tr.ui(tr("unitpage.hint")), font=("Segoe UI", 9),
                             bg=BG, fg=MUTED, anchor=app.anchor)
        self.hint.pack(fill="x", padx=14)
        area = tk.Frame(g, bg=BG)
        area.pack(fill="both", expand=True, padx=(8, 4) if not tr.rtl else (4, 8), pady=(4, 8))
        self.canvas = tk.Canvas(area, bg=BG, highlightthickness=0)
        bar = ttk.Scrollbar(area, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side=e, fill="y")
        self.canvas.pack(side=s, fill="both", expand=True)
        self.grid_frame = tk.Frame(self.canvas, bg=BG)
        self.window = self.canvas.create_window(0, 0, window=self.grid_frame, anchor="nw")
        self.grid_frame.bind("<Configure>", lambda ev: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._resized)
        for w in (self.canvas, self.grid_frame):
            w.bind("<MouseWheel>", self._wheel)
        self.empty = tk.Label(self.grid_frame, text=tr.ui(tr("summary.no_systems")),
                              font=("Segoe UI", 11), bg=BG, fg=MUTED)

    def _resized(self, event):
        self.canvas.itemconfigure(self.window, width=event.width)
        cols = grid_columns(event.width, TILE_WIDTH, lo=1, hi=6)
        if cols != self.columns:
            self.columns = cols
            self._layout()

    def _layout(self):
        if not self.columns:
            return
        for w in (self.empty, *self.tiles.values()):
            w.grid_forget()
        tiles = [self.tiles[k] for k in self.order]
        for tile, (r, c) in zip(tiles, grid_positions(len(tiles), self.columns, self.tr.rtl)):
            tile.grid(row=r, column=c, padx=6, pady=6, sticky="nsew")
        for c in range(max(self.columns, 8)):
            self.grid_frame.columnconfigure(c, weight=1 if c < self.columns else 0,
                                            uniform="tile" if c < self.columns else "")
        if not tiles:
            self.empty.grid(row=0, column=0, columnspan=self.columns, pady=20)

    def _wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def show(self, summary: ScanSummary):
        """New scan results: rebuild the tiles; refresh the open unit, if any."""
        for tile in self.tiles.values():
            tile.destroy()
        self.rows = {r.key: r for r in summary.rows}
        self.order = [r.key for r in summary.rows]
        self.tiles = {r.key: UnitTile(self.grid_frame, r, self.tr,
                                      lambda k=r.key: self.app.open_unit_page(k), self._wheel)
                      for r in summary.rows}
        self.count_var.set(self.tr.ui(units_count_text(summary, self.tr)) if summary.rows else "")
        self._layout()
        if self.open_key is not None:
            if self.open_key in self.rows:
                self._fill_unit(self.rows[self.open_key])
            else:
                self.app.close_unit_page()

    # ------------------------------------------------------------------ one unit
    def _build_unit(self):
        """One control unit: its own menu (ECU information, Trouble codes,
        Live data) takes the main menu's place (the window hides that one),
        a title bar, and the section. The buttons are in the window's footer;
        the header's path names the unit and the section."""
        app, tr = self.app, self.tr
        s = app.start
        u = self.unit_view = ttk.Frame(self)
        # kept for the path and the tests; the title bar shows the section
        self.unit_name = tk.StringVar()
        self.unit_status = tk.StringVar()
        self.unit_address = tk.StringVar()
        items = [(key, tr(f"unitpage.menu.{key}"), lambda k=key: app.show_unit_section(k), key)
                 for key in SECTIONS]
        self.menu = SideMenu(u, tr, items, width=190)
        self.menu.pack(side=s, fill="y")
        right = ttk.Frame(u)
        right.pack(side=s, fill="both", expand=True, padx=(8, 0) if not tr.rtl else (0, 8))
        bar = tk.Frame(right, bg=TITLE_BG, highlightthickness=1, highlightbackground=BORDER)
        bar.pack(fill="x")
        self.section_title = tk.StringVar()
        tk.Label(bar, textvariable=self.section_title, font=("Segoe UI Semibold", 13),
                 bg=TITLE_BG, fg=TEXT).pack(pady=7)
        self.content = ttk.Frame(right)
        self.content.pack(fill="both", expand=True)
        self.frames = {key: ttk.Frame(self.content) for key in SECTIONS}

        # ECU information
        self.info_view = ScrollableFrame(self.frames[INFO], rtl=tr.rtl)
        self.info_view.pack(fill="both", expand=True)

        # Trouble codes: one table, DTC | Status | Description
        f = self.frames[CODES]
        style = ttk.Style()
        style.configure("Codes.Treeview", font=("Segoe UI", 12), rowheight=54)
        style.configure("Codes.Treeview.Heading", font=("Segoe UI", 11), padding=(6, 6))
        self.codes_count = tk.StringVar()
        self.codes_tree = app._make_tree(f, [
            ("code", "unitpage.col_dtc", 150, "text", False),
            ("status", "unitpage.col_status", 170, "text", False),
            ("desc", "unitpage.col_desc", 420, "text", True)], style="Codes.Treeview")
        self.codes_tree.tag_configure("odd", background="#f8fafc")
        self.codes_tree.tag_configure("note", foreground=MUTED)
        # the footer's Search Google / YouTube use the selected code
        ttk.Checkbutton(f, text=tr.ui(tr("search.in_arabic")),
                        variable=app.search_arabic).pack(side="bottom", anchor=app.anchor,
                                                         pady=(4, 0))
        self.codes_tree.pack(fill="both", expand=True)
        self.codes_tree.bind("<<TreeviewSelect>>", lambda e: self._code_picked())
        self.code_of: dict[str, str] = {}

        # Live data: the OBD2 live panel (built by the window), or a message
        f = self.frames[LIVE]
        self.live_host = ttk.Frame(f)
        self.live_none = ttk.Frame(f)
        tk.Label(self.live_none, text=tr.ui(tr("unitpage.live_none"), 70),
                 font=("Segoe UI Semibold", 13), fg=TEXT,
                 justify="right" if tr.rtl else "left").pack(anchor=app.anchor, pady=(20, 6))
        tk.Label(self.live_none, text=tr.ui(tr("unitpage.live_none_why"), 90), font=FONT,
                 fg=MUTED, justify="right" if tr.rtl else "left").pack(anchor=app.anchor)

    def _code_picked(self):
        sel = self.codes_tree.selection()
        self.app._code_selected("unit", self.code_of.get(sel[0]) if sel else None)

    def open_unit(self, key: str, section: str, came_from: str):
        row = self.rows.get(key)
        if row is None:
            return False
        self.open_key, self.came_from = key, came_from
        self._fill_unit(row)
        self.grid_view.pack_forget()
        self.unit_view.pack(fill="both", expand=True)
        self.show_section(section)
        return True

    def close_unit(self):
        self.open_key = None
        self.unit_view.pack_forget()
        self.grid_view.pack(fill="both", expand=True)

    def show_section(self, section: str):
        self.section = section if section in SECTIONS else CODES
        for key, frame in self.frames.items():
            if key == self.section:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        self.menu.set_active(self.section)
        self.section_title.set(self.tr.ui(self.tr(f"unitpage.menu.{self.section}")))

    def has_live(self, row: SystemRow | None = None) -> bool:
        """OBD2 live data is there for a unit that answers OBD2."""
        row = row or self.rows.get(self.open_key)
        return row is not None and row.obd_ecu is not None

    def _fill_unit(self, row: SystemRow):
        app, tr = self.app, self.tr
        self.unit_name.set(tr.ui(row.name))
        self.unit_status.set(tr.ui(unit_status_text(row, tr)))
        address = tr("autoscan.unit_address", address=row.address)
        if row.note:
            address = f"{address}  ·  {row.note}"
        self.unit_address.set(tr.ui(address, 150))
        self._fill_info(row)
        # trouble codes: every code with its type, or why there are none
        tree = self.codes_tree
        tree.delete(*tree.get_children())
        self.code_of = {}
        if row.result in (SYS_OK, SYS_FAULTS):
            codes = unit_list_codes(row, tr)
            for i, (code, text, kind) in enumerate(codes):
                iid = f"c{i}"
                self.code_of[iid] = code
                tree.insert("", "end", iid=iid, tags=("odd",) if i % 2 else (),
                            values=app._row(code, kind, wrap_desc(text, tr)))
            if not codes:
                tree.insert("", "end", iid="none", tags=("note",),
                            values=app._row("", "", tr("unitpage.no_codes")))
        else:
            tree.insert("", "end", iid="none", tags=("note",),
                        values=app._row("", "", tr("autoscan.unit_not_read")))
        self.codes_count.set(tr.ui(unit_status_text(row, tr)))
        app._code_selected("unit", None)
        # live data
        if self.has_live(row):
            self.live_none.pack_forget()
            self.live_host.pack(fill="both", expand=True)
        else:
            self.live_host.pack_forget()
            self.live_none.pack(fill="both", expand=True)

    def _fill_info(self, row: SystemRow):
        app, tr = self.app, self.tr
        result, obd_name = app.unit_details(row)
        sections, notes = unit_info_sections(row, result, obd_name, tr)
        view = self.info_view
        view.clear()
        inner, rtl = view.inner, tr.rtl
        label_col, value_col = (1, 0) if rtl else (0, 1)
        sticky = "e" if rtl else "w"
        inner.columnconfigure(value_col, weight=1)
        r = 0
        for title, pairs in sections:
            tk.Label(inner, text=tr.ui(title), font=("Segoe UI Semibold", 12), bg="#ffffff",
                     fg=TEXT).grid(row=r, column=0, columnspan=2, sticky=sticky,
                                   padx=12, pady=(12, 4))
            r += 1
            for label, value in pairs:
                tk.Label(inner, text=tr.ui(label), font=FONT, bg="#ffffff", fg=MUTED).grid(
                    row=r, column=label_col, sticky=sticky, padx=(24, 12) if not rtl else (12, 24),
                    pady=2)
                tk.Label(inner, text=tr.ui(str(value), 70), font=FONT_BOLD, bg="#ffffff",
                         fg=TEXT, justify="right" if rtl else "left").grid(
                    row=r, column=value_col, sticky=sticky, padx=12, pady=2)
                r += 1
        for note in notes:
            tk.Label(inner, text=tr.ui(note, 100), font=("Segoe UI", 9), bg="#ffffff", fg=MUTED,
                     justify="right" if rtl else "left").grid(
                row=r, column=0, columnspan=2, sticky=sticky, padx=12, pady=(8 if r else 0, 0))
            r += 1

