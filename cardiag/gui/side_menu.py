"""The menu on the side of step 3: Auto scan, Control units and Live data
(and the session log, kept apart at the bottom). Report is a footer button.

CarDiag only reads, so there is no service, coding or programming entry. In
Arabic the menu is on the right. The small icons are drawn with lines, so
no image files are needed.
"""

from __future__ import annotations

import tkinter as tk

MENU_BG = "#1e293b"
ITEM_FG = "#e2e8f0"
ACTIVE_BG = "#0d9488"
HOVER_BG = "#334155"
FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")


def draw_icon(c: tk.Canvas, kind: str, color: str):
    """18 x 18 px line icons of our own."""
    c.delete("all")
    if kind == "auto_scan":                  # a box with branches: systems under OBD
        c.create_rectangle(6, 1, 12, 5, outline=color, width=2)
        c.create_line(9, 5, 9, 9, fill=color, width=2)
        c.create_line(3, 9, 15, 9, fill=color, width=2)
        for x in (3, 9, 15):
            c.create_line(x, 9, x, 12, fill=color, width=2)
            c.create_rectangle(x - 2, 12, x + 2, 16, outline=color, width=2)
    elif kind == "units":                    # a grid of modules
        for x in (2, 10):
            for y in (2, 10):
                c.create_rectangle(x, y, x + 6, y + 6, outline=color, width=2)
    elif kind == "live":                     # a pulse line
        c.create_line(1, 10, 5, 10, 7, 4, 10, 15, 12, 9, 17, 9, fill=color, width=2)
    elif kind == "info":                     # an "i" in a circle
        c.create_oval(2, 2, 16, 16, outline=color, width=2)
        c.create_line(9, 8, 9, 13, fill=color, width=2)
        c.create_line(9, 5, 9, 6, fill=color, width=2)
    elif kind == "codes":                    # a warning triangle
        c.create_polygon(9, 2, 17, 16, 1, 16, outline=color, fill="", width=2)
        c.create_line(9, 7, 9, 11, fill=color, width=2)
        c.create_line(9, 13, 9, 14, fill=color, width=2)
    elif kind == "report":                   # a page with lines
        c.create_rectangle(3, 1, 15, 17, outline=color, width=2)
        for y in (6, 10, 13):
            c.create_line(6, y, 12, y, fill=color, width=1)
    else:                                    # log: lines of text
        for y in (4, 9, 14):
            c.create_line(2, y, 16, y, fill=color, width=2)


# the main menu is dark; the menu inside a control unit is light
DARK = {"bg": MENU_BG, "fg": ITEM_FG, "active_bg": ACTIVE_BG, "active_fg": ITEM_FG,
        "hover_bg": HOVER_BG}
LIGHT = {"bg": "#e8edf3", "fg": "#1f2937", "active_bg": ACTIVE_BG, "active_fg": "#ffffff",
         "hover_bg": "#d5dde7"}


class SideMenu(tk.Frame):
    """items: (key, label, command, icon). A page item stays highlighted;
    an action item (Report) runs and leaves the highlight where it was."""

    def __init__(self, parent, tr, items, bottom_items=(), width=190, colors=None):
        self.colors = colors or DARK
        super().__init__(parent, bg=self.colors["bg"], width=width)
        self.tr = tr
        self.pack_propagate(False)
        self.rows: dict[str, tuple[tk.Frame, tk.Canvas, tk.Label, str]] = {}
        self.commands: dict[str, object] = {}
        self.active: str | None = None
        anchor = "e" if tr.rtl else "w"
        for key, label, command, icon in items:
            self._add(key, label, command, icon, anchor, "top")
        for key, label, command, icon in reversed(bottom_items):
            self._add(key, label, command, icon, anchor, "bottom")

    def _add(self, key, label, command, icon, anchor, side):
        col = self.colors
        row = tk.Frame(self, bg=col["bg"], cursor="hand2")
        row.pack(side=side, fill="x", pady=1)
        s = "right" if self.tr.rtl else "left"
        c = tk.Canvas(row, width=18, height=18, bg=col["bg"], highlightthickness=0)
        c.pack(side=s, padx=(14, 10) if not self.tr.rtl else (10, 14), pady=10)
        draw_icon(c, icon, col["fg"])
        lab = tk.Label(row, text=self.tr.ui(label), bg=col["bg"], fg=col["fg"], font=FONT,
                       anchor=anchor)
        lab.pack(side=s, fill="x", expand=True)
        self.rows[key] = (row, c, lab, icon)
        self.commands[key] = command
        for w in (row, c, lab):
            w.bind("<Button-1>", lambda e, k=key: self.invoke(k))
            w.bind("<Enter>", lambda e, k=key: self._paint(k, hover=True))
            w.bind("<Leave>", lambda e, k=key: self._paint(k))

    def keys(self) -> list[str]:
        return list(self.rows)

    def invoke(self, key: str):
        command = self.commands.get(key)
        if command:
            command()

    def set_active(self, key: str | None):
        self.active = key
        for k in self.rows:
            self._paint(k)

    def _paint(self, key: str, hover: bool = False):
        row, c, lab, icon = self.rows[key]
        col, active = self.colors, key == self.active
        bg = col["active_bg"] if active else col["hover_bg"] if hover else col["bg"]
        fg = col["active_fg"] if active else col["fg"]
        for w in (row, c):
            w.configure(bg=bg)
        draw_icon(c, icon, fg)
        lab.configure(bg=bg, fg=fg, font=FONT_BOLD if active else FONT)
