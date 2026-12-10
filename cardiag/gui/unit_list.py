"""The Auto scan "List": one numbered line per control unit, with its codes
under it.

  1   Engine Control Module (ECM)  [check-engine]     Fault | 4   [ -> ]
        P0301   Cylinder 1 misfire detected                Stored
        ...

A click on a unit's line selects it (Enter System opens it); the arrow, a
double-click or Enter opens it. Mirrored in Arabic. The texts come from
presentation.py (unit_list_status, unit_list_codes); this file only draws.
"""

from __future__ import annotations

import tkinter as tk

from ..i18n import Translator
from ..presentation import unit_list_codes, unit_list_status
from ..quickscan import SYS_ERROR, SYS_FAULTS, SYS_OK, SystemRow
from . import mil_icon
from .widgets import KIND_COLORS, ScrollableFrame

HEAD_BG = "#e2e8f0"
HEAD_SELECTED = "#cbd5e1"
CODE_BG = "#ffffff"
LINE = "#cbd5e1"
NAME_FG = "#0f172a"
ARROW_BG = "#334155"
ARROW_HOVER = "#0d9488"
STATUS_FG = {SYS_FAULTS: "#b91c1c", SYS_OK: "#15803d", SYS_ERROR: "#b45309"}
MUTED = "#64748b"
FONT_NUM = ("Segoe UI", 13)
FONT_NAME = ("Segoe UI", 13)
FONT_STATUS = ("Segoe UI", 12, "bold")
FONT_CODE = ("Consolas", 12)
FONT_DESC = ("Segoe UI", 11)
FONT_KIND = ("Segoe UI", 11, "bold")
DESC_CHARS = 70          # characters per line before a description wraps


class UnitLine:
    """The widgets of one unit's line (kept so tests can look at them)."""

    def __init__(self, key: str, frame: tk.Frame, name: tk.Label, status: tk.Label,
                 arrow: tk.Canvas, mil: tk.Label | None, codes: list[tuple[str, str, str]]):
        self.key, self.frame, self.name, self.status = key, frame, name, status
        self.arrow, self.mil, self.codes = arrow, mil, codes


class UnitList(ScrollableFrame):
    def __init__(self, parent, tr: Translator, on_select=None, on_open=None):
        super().__init__(parent, rtl=tr.rtl)
        self.tr = tr
        self.on_select = on_select
        self.on_open = on_open
        self.start = "right" if tr.rtl else "left"
        self.end = "left" if tr.rtl else "right"
        self.anchor = "e" if tr.rtl else "w"
        self.lines: dict[str, UnitLine] = {}
        self.order: list[str] = []
        self.selected: str | None = None
        self.mil_image = mil_icon.photo(self)
        self.empty_text: str | None = None

    # ------------------------------------------------------------------ data
    def show(self, rows: list[SystemRow], empty_text: str = ""):
        top = self.canvas.yview()[0]
        for child in self.inner.winfo_children():
            child.destroy()
        self.lines, self.order = {}, []
        self.empty_text = None
        if not rows:
            self.empty_text = empty_text
            tk.Label(self.inner, text=self.tr.ui(empty_text), font=FONT_DESC, fg=MUTED,
                     bg=CODE_BG, anchor=self.anchor).pack(fill="x", padx=12, pady=12)
        for i, row in enumerate(rows, 1):
            self._add(i, row)
        if self.selected not in self.lines:
            self.selected = None
        self._paint_all()
        self.update_idletasks()
        self.canvas.yview_moveto(top)

    def _add(self, number: int, row: SystemRow):
        tr, s, e = self.tr, self.start, self.end
        head = tk.Frame(self.inner, bg=HEAD_BG, highlightthickness=1,
                        highlightbackground=LINE, cursor="hand2")
        head.pack(fill="x")
        num = tk.Label(head, text=str(number), font=FONT_NUM, width=4, bg=HEAD_BG, fg=NAME_FG)
        num.pack(side=s, pady=10)
        arrow = tk.Canvas(head, width=54, height=34, bg=ARROW_BG, highlightthickness=0,
                          cursor="hand2")
        arrow.pack(side=e, padx=10, pady=6)
        self._draw_arrow(arrow, ARROW_BG)
        status = tk.Label(head, text=tr.ui(unit_list_status(row, tr)), font=FONT_STATUS,
                          width=14, anchor=self.anchor, bg=HEAD_BG,
                          fg=STATUS_FG.get(row.result, MUTED))
        status.pack(side=e, padx=(0, 6))
        name = tk.Label(head, text=tr.ui(row.full_name or row.name), font=FONT_NAME,
                        bg=HEAD_BG, fg=NAME_FG if row.answered or row.result == SYS_OK else MUTED,
                        anchor=self.anchor)
        name.pack(side=s, padx=(4, 0))
        mil = None
        if row.mil_on:
            mil = tk.Label(head, image=self.mil_image, bg=HEAD_BG, bd=0)
            mil.pack(side=s, padx=10)
        codes = unit_list_codes(row, tr)
        line = UnitLine(row.key, head, name, status, arrow, mil, codes)
        self.lines[row.key] = line
        self.order.append(row.key)
        for w in (head, num, name, status) + ((mil,) if mil else ()):
            w.bind("<Button-1>", lambda ev, k=row.key: self._click(k))
            w.bind("<Double-Button-1>", lambda ev, k=row.key: self._open(k))
        arrow.bind("<Button-1>", lambda ev, k=row.key: self._open(k))
        arrow.bind("<Enter>", lambda ev, c=arrow: self._draw_arrow(c, ARROW_HOVER))
        arrow.bind("<Leave>", lambda ev, c=arrow: self._draw_arrow(c, ARROW_BG))
        for code, text, kind in codes:
            self._add_code(code, text, kind)

    def _add_code(self, code: str, text: str, kind: str):
        tr, s, e = self.tr, self.start, self.end
        box = tk.Frame(self.inner, bg=CODE_BG, highlightthickness=1, highlightbackground=LINE)
        box.pack(fill="x")
        tk.Label(box, text=" ", width=4, bg=CODE_BG).pack(side=s)
        tk.Label(box, text=code, font=FONT_CODE, width=9, anchor=self.anchor,
                 bg=CODE_BG).pack(side=s, pady=8)
        tk.Label(box, text=kind, font=FONT_KIND, width=14, anchor=self.anchor, bg=CODE_BG,
                 fg=_kind_color(kind, tr)).pack(side=e, padx=(0, 76) if not tr.rtl else (76, 0))
        tk.Label(box, text=tr.ui(text, DESC_CHARS), font=FONT_DESC, anchor=self.anchor,
                 justify="right" if tr.rtl else "left", bg=CODE_BG).pack(
            side=s, fill="x", expand=True, padx=8)

    def _draw_arrow(self, c: tk.Canvas, bg: str):
        """A thick arrow pointing into the unit (to the left in Arabic)."""
        c.delete("all")
        c.configure(bg=bg)
        pts = [(12, 13), (30, 13), (30, 7), (43, 17), (30, 27), (30, 21), (12, 21)]
        if self.tr.rtl:
            pts = [(54 - x, y) for x, y in pts]
        c.create_polygon(*[v for p in pts for v in p], fill="#ffffff", outline="#ffffff")

    # ------------------------------------------------------------------ selection
    def select(self, key: str | None):
        self.selected = key if key in self.lines else None
        self._paint_all()
        if self.selected:
            self.see(self.selected)

    def see(self, key: str):
        line = self.lines.get(key)
        if line is None:
            return
        self.update_idletasks()
        total = max(self.inner.winfo_height(), 1)
        y, h = line.frame.winfo_y(), line.frame.winfo_height()
        top, bottom = self.canvas.yview()
        if y / total < top or (y + h) / total > bottom:
            self.canvas.yview_moveto(max(0.0, y / total - 0.05))

    def _paint_all(self):
        for key, line in self.lines.items():
            bg = HEAD_SELECTED if key == self.selected else HEAD_BG
            line.frame.configure(bg=bg, highlightbackground=NAME_FG if key == self.selected
                                 else LINE)
            for w in line.frame.winfo_children():
                if w is not line.arrow:
                    w.configure(bg=bg)

    def _click(self, key: str):
        self.select(key)
        if self.on_select:
            self.on_select(key)

    def _open(self, key: str):
        self.select(key)
        if self.on_open:
            self.on_open(key)


def _kind_color(kind_text: str, tr: Translator) -> str:
    for kind, color in KIND_COLORS.items():
        if tr(f"kind.{kind}") == kind_text:
            return color
    return MUTED
