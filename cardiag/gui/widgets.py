"""Window pieces: scrollable area, grouped fault-code view, live-data graph.

They only draw. Grouping, wording and scaling come from cardiag/presentation.py.
"""

from __future__ import annotations

import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from ..i18n import Translator
from ..obd import dtc as dtc_mod
from ..presentation import KindGroup, SeriesBuffer, format_value, nice_ticks

KIND_COLORS = {"Stored": "#c62828", "Pending": "#ef6c00", "Permanent": "#6a1b9a",
               "History": "#455a64"}
KIND_BG = {"Stored": "#fdecea", "Pending": "#fff3e0", "Permanent": "#f3e5f5",
           "History": "#eceff1"}
MUTED = "#6b6b6b"
SELECTED_BG = "#dbeafe"


class ScrollableFrame(ttk.Frame):
    """A frame whose contents scroll vertically (mouse wheel works too)."""

    def __init__(self, parent, rtl: bool = False, **kw):
        super().__init__(parent, **kw)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, background="#ffffff")
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.vbar.pack(side="left" if rtl else "right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, background="#ffffff")
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win, width=e.width))
        for w in (self.canvas, self.inner):
            w.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self._wheel))
            w.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

    def _wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def clear(self):
        for child in self.inner.winfo_children():
            child.destroy()
        self.canvas.yview_moveto(0)


class CodesView(ScrollableFrame):
    """Fault codes grouped by type (stored / pending / permanent), then module."""

    DESC_WIDTH = 92     # characters per line before wrapping a description

    def __init__(self, parent, tr: Translator, on_select=None, **kw):
        super().__init__(parent, rtl=tr.rtl, **kw)
        self.on_select = on_select      # called with the clicked code, or None
        self.selected: tuple[str, tk.Frame] | None = None
        self.tr = tr
        self.rtl = tr.rtl
        self.start = "right" if self.rtl else "left"
        self.anchor = "e" if self.rtl else "w"

    def _label(self, parent, text, width=None, **kw):
        kw.setdefault("background", parent.cget("background"))
        kw.setdefault("justify", "right" if self.rtl else "left")
        return tk.Label(parent, text=self.tr.ui(text, width), anchor=self.anchor, **kw)

    def clear(self):
        super().clear()
        self.select(None, None)

    def select(self, code: str | None, line: tk.Frame | None):
        """Mark one code row as selected (a click on it), or none."""
        if self.selected and self.selected[1].winfo_exists():
            self._paint(self.selected[1], "#ffffff")
        self.selected = (code, line) if code and line else None
        if self.selected:
            self._paint(line, SELECTED_BG)
        if self.on_select:
            self.on_select(code if self.selected else None)

    @staticmethod
    def _paint(line: tk.Frame, color: str):
        line.configure(background=color)
        for child in line.winfo_children():
            child.configure(background=color)

    def show_message(self, text: str, intro: list[tuple[str, str]] | None = None):
        self.show_groups([], intro)
        self._label(self.inner, text, width=110, font=("Segoe UI", 11), foreground=MUTED).pack(
            anchor=self.anchor, padx=16, pady=16)

    def show_groups(self, groups: list[KindGroup], intro: list[tuple[str, str]] | None = None):
        """'intro': optional (style, text) lines shown above the groups;
        style is 'title', 'text' or 'muted'."""
        self.clear()
        fonts = {"title": ("Segoe UI", 12, "bold"), "text": ("Segoe UI", 10),
                 "muted": ("Segoe UI", 9)}
        for style, text in intro or []:
            self._label(self.inner, text, width=110, font=fonts.get(style, fonts["text"]),
                        foreground=MUTED if style == "muted" else "#000000").pack(
                anchor=self.anchor, padx=12, pady=(8 if style == "title" else 1, 0))
        # module codes can carry a failure type (C0200-1C): widen the code column
        code_width = max([7] + [len(r.code) + 1 for g in groups for m in g.modules for r in m.codes])
        for g in groups:
            color = KIND_COLORS.get(g.kind, "#000000")
            box = tk.Frame(self.inner, background="#ffffff")
            box.pack(fill="x", padx=10, pady=(10, 2))
            head = tk.Frame(box, background=KIND_BG.get(g.kind, "#f0f0f0"))
            head.pack(fill="x")
            tk.Frame(head, background=color, width=5).pack(side=self.start, fill="y")
            texts = tk.Frame(head, background=head.cget("background"))
            texts.pack(side=self.start, fill="x", expand=True, padx=8, pady=4)
            self._label(texts, g.title, font=("Segoe UI", 12, "bold"), foreground=color).pack(
                anchor=self.anchor)
            self._label(texts, g.help, width=110, font=("Segoe UI", 9), foreground=MUTED).pack(
                anchor=self.anchor)
            if not g.modules:
                self._label(box, self.tr("codes.group_empty"), font=("Segoe UI", 10),
                            foreground=MUTED).pack(anchor=self.anchor, padx=20, pady=4)
                continue
            for m in g.modules:
                if m.label:            # one control unit's codes need no module heading
                    self._label(box, m.label, font=("Segoe UI", 10, "bold"),
                                foreground="#333333").pack(anchor=self.anchor, padx=14,
                                                           pady=(6, 2))
                for row in m.codes:
                    line = tk.Frame(box, background="#ffffff")
                    line.pack(fill="x", padx=(28, 8) if not self.rtl else (8, 28), pady=1)
                    tk.Label(line, text=row.code, font=("Consolas", 11, "bold"), foreground=color,
                             background="#ffffff", width=code_width, anchor=self.anchor).pack(
                        side=self.start, anchor="n")
                    known = row.status == dtc_mod.KNOWN
                    self._label(line, row.description, width=self.DESC_WIDTH,
                                font=("Segoe UI", 10, "" if known else "italic"),
                                foreground="#000000" if known else MUTED).pack(
                        side=self.start, anchor="n", padx=6)
                    if self.on_select:
                        for w in (line, *line.winfo_children()):
                            w.configure(cursor="hand2")
                            w.bind("<Button-1>", lambda e, c=row.code, ln=line: self.select(c, ln))
        tk.Frame(self.inner, background="#ffffff", height=12).pack()


class LiveGraph(tk.Canvas):
    """Draws up to two live values over the last 60 seconds.

    Each line has its own scale: line 1 on the left axis, line 2 on the right.
    Time runs left to right in both languages, as on any scope.
    """

    COLORS = ("#1565c0", "#e65100")
    PAD_L, PAD_R, PAD_T, PAD_B = 62, 62, 30, 26

    def __init__(self, parent, tr: Translator, window_s: float = 60.0, **kw):
        kw.setdefault("background", "#ffffff")
        kw.setdefault("highlightthickness", 1)
        kw.setdefault("highlightbackground", "#d0d0d0")
        super().__init__(parent, **kw)
        self.tr = tr
        self.window_s = window_s
        self.series: list[dict | None] = [None, None]
        self._pending = False
        self.bind("<Configure>", lambda e: self.request_redraw())

    def set_series(self, index: int, key, label: str = "", unit: str = ""):
        if key is None:
            self.series[index] = None
        else:
            self.series[index] = {"key": key, "label": label, "unit": unit,
                                  "buf": SeriesBuffer(self.window_s)}
        self.request_redraw()

    def add(self, t: float, values: dict):
        for s in self.series:
            if s and s["key"] in values:
                s["buf"].add(t, values[s["key"]])
        self.request_redraw()

    def clear_data(self):
        for s in self.series:
            if s:
                s["buf"].clear()
        self.request_redraw()

    def request_redraw(self):
        if not self._pending:
            self._pending = self.after(150, self._redraw)

    def destroy(self):
        # the window is rebuilt on a language change or on going back to the
        # brand screen: a redraw still waiting would hit a deleted canvas
        if self._pending:
            self.after_cancel(self._pending)
            self._pending = False
        super().destroy()

    def _redraw(self):
        self._pending = False
        try:
            self._draw()
        except tk.TclError:
            pass

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 120 or h < 80:
            return
        x0, x1 = self.PAD_L, w - self.PAD_R
        # the two value titles; on a narrow graph they are on two lines, not on top of each other
        legend = []
        for idx, s in enumerate(self.series):
            if s:
                last = s["buf"].points[-1][1] if s["buf"].points else None
                legend.append((idx, f"{s['label']}: {format_value(last) if last is not None else '--'}"
                                    f" {s['unit']}".strip()))
        bold = tkfont.Font(family="Segoe UI", size=9, weight="bold")
        stacked = len(legend) == 2 and (sum(bold.measure(t) for _, t in legend) + 16 > x1 - x0)
        y0, y1 = self.PAD_T + (14 if stacked else 0), h - self.PAD_B
        self.create_rectangle(x0, y0, x1, y1, outline="#c8c8c8")
        active = [s for s in self.series if s]
        if not active:
            self.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=self.tr.ui(self.tr("live.graph_hint")),
                             fill=MUTED, font=("Segoe UI", 10))
            return
        now = time.monotonic()
        # time axis: -60 s ... 0
        sec = self.tr("unit.s")
        for i in range(0, int(self.window_s) + 1, 10):
            x = x1 - (i / self.window_s) * (x1 - x0)
            self.create_line(x, y1, x, y1 + 4, fill="#888888")
            self.create_text(x, y1 + 13, text=f"-{i}" if i else "0", fill=MUTED, font=("Segoe UI", 8))
        self.create_text(x1 + 10, y1 + 13, text=self.tr.ui(sec), anchor="w", fill=MUTED,
                         font=("Segoe UI", 8))

        # legend: line 1 on the left, line 2 on the right (or below it when narrow)
        for idx, text in legend:
            color = self.COLORS[idx]
            if idx == 1:
                self.create_text(x1, 28 if stacked else 14, text=self.tr.ui(text), anchor="e",
                                 fill=color, font=("Segoe UI", 9, "bold"))
            else:
                self.create_text(x0, 14, text=self.tr.ui(text), anchor="w", fill=color,
                                 font=("Segoe UI", 9, "bold"))

        any_data = False
        for idx, s in enumerate(self.series):
            if not s:
                continue
            rng = s["buf"].value_range()
            if rng is None:
                continue
            any_data = True
            ticks = nice_ticks(rng[0], rng[1], 5)
            lo, hi = ticks[0], ticks[-1]
            span = (hi - lo) or 1.0
            color = self.COLORS[idx]

            def ypos(v):
                return y1 - (v - lo) / span * (y1 - y0)

            for t in ticks:
                y = ypos(t)
                if idx == 0 or not self.series[0]:
                    self.create_line(x0, y, x1, y, fill="#eeeeee")
                if idx == 0:
                    self.create_text(x0 - 6, y, text=format_value(t), anchor="e", fill=color,
                                     font=("Segoe UI", 8))
                else:
                    self.create_text(x1 + 6, y, text=format_value(t), anchor="w", fill=color,
                                     font=("Segoe UI", 8))
            coords = []
            for t, v in s["buf"].points:
                age = now - t
                if age > self.window_s:
                    continue
                coords += [x1 - age / self.window_s * (x1 - x0), ypos(v)]
            if len(coords) >= 4:
                self.create_line(*coords, fill=color, width=2)
            elif len(coords) == 2:
                self.create_oval(coords[0] - 2, coords[1] - 2, coords[0] + 2, coords[1] + 2,
                                 fill=color, outline=color)
        if not any_data:
            self.create_text((x0 + x1) / 2, (y0 + y1) / 2,
                             text=self.tr.ui(self.tr("live.graph_no_data")),
                             fill=MUTED, font=("Segoe UI", 10))
