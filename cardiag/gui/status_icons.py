"""The three status icons in the step 3 header: battery, VCI (the J2534
cable) and internet, side by side. Drawn with lines, no image files.

What the icons mean is decided outside the window code
(presentation.battery_level / header_tips); here they are only drawn. A
hover over an icon shows its text (e.g. the cable name).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..presentation import (BATTERY_COLORS, battery_level, battery_text, header_tips,
                            odometer_text)

ON = "#16a34a"
OFF = "#9ca3af"
BAD = "#dc2626"
FONT_BOLD = ("Segoe UI", 11, "bold")
ODO_FG = "#334155"


class Tooltip:
    """A small text box under a widget while the mouse is over it."""

    def __init__(self, widget, text: str = "", rtl: bool = False):
        self.widget, self.text, self.rtl = widget, text, rtl
        self.tip: tk.Toplevel | None = None
        widget.bind("<Enter>", lambda e: self.show(), add="+")
        widget.bind("<Leave>", lambda e: self.hide(), add="+")

    def show(self):
        self.hide()
        if not self.text:
            return
        w = self.widget
        tip = self.tip = tk.Toplevel(w)
        tip.wm_overrideredirect(True)
        tk.Label(tip, text=self.text, font=("Segoe UI", 9), bg="#111827", fg="#ffffff",
                 padx=8, pady=4, justify="right" if self.rtl else "left").pack()
        tip.update_idletasks()
        x = w.winfo_rootx() + (w.winfo_width() - tip.winfo_reqwidth() if self.rtl else 0)
        tip.wm_geometry(f"+{max(0, x)}+{w.winfo_rooty() + w.winfo_height() + 4}")

    def hide(self):
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


def draw_battery(c: tk.Canvas, color: str):
    """A car battery: a box with two posts, + and -."""
    c.delete("all")
    c.create_rectangle(3, 7, 31, 23, outline=color, width=2, fill="#ffffff")
    c.create_rectangle(7, 3, 12, 7, outline=color, fill=color)
    c.create_rectangle(22, 3, 27, 7, outline=color, fill=color)
    c.create_line(7, 15, 13, 15, fill=color, width=2)          # +
    c.create_line(10, 12, 10, 18, fill=color, width=2)
    c.create_line(21, 15, 27, 15, fill=color, width=2)         # -


def draw_plug(c: tk.Canvas, color: str, connected: bool):
    """A cable plug; a gap and a cross when nothing is connected."""
    c.delete("all")
    c.create_line(1, 15, 9, 15, fill=color, width=2)           # cable
    c.create_rectangle(9, 8, 19, 22, outline=color, width=2, fill=color if connected else "")
    c.create_line(19, 11, 25, 11, fill=color, width=2)         # pins
    c.create_line(19, 19, 25, 19, fill=color, width=2)
    if not connected:
        c.create_line(26, 7, 33, 14, fill=BAD, width=2)
        c.create_line(33, 7, 26, 14, fill=BAD, width=2)


def draw_globe(c: tk.Canvas, color: str, online: bool | None):
    """A globe; a cross when offline, dashed while not checked yet."""
    c.delete("all")
    dash = (2, 2) if online is None else None
    c.create_oval(5, 3, 29, 27, outline=color, width=2, dash=dash)
    c.create_oval(12, 3, 22, 27, outline=color, width=1, dash=dash)
    c.create_line(5, 15, 29, 15, fill=color, width=1, dash=dash)
    c.create_line(7, 9, 27, 9, fill=color, width=1, dash=dash)
    c.create_line(7, 21, 27, 21, fill=color, width=1, dash=dash)
    if online is False:
        c.create_line(22, 18, 33, 29, fill=BAD, width=3)
        c.create_line(33, 18, 22, 29, fill=BAD, width=3)


class StatusIcons(tk.Frame):
    """Battery (with the voltage), VCI, internet and the odometer, in that
    order from the start side (mirrored in Arabic)."""

    def __init__(self, parent, tr, bg=None, prefs: dict | None = None):
        if bg is None:          # a ttk frame has no -background: use its style's
            bg = ttk.Style().lookup("TFrame", "background") or "#f0f0f0"
        super().__init__(parent, bg=bg)
        self.tr = tr
        self.prefs = prefs if prefs is not None else {}     # the units (Settings)
        side = "right" if tr.rtl else "left"
        self.volts = None
        self.vci_name: str | None = None
        self.protocol: str | None = None
        self.online: bool | None = None
        self.odometer = None            # km, None when the car did not report it

        def canvas():
            return tk.Canvas(self, width=34, height=30, bg=bg, highlightthickness=0)

        self.battery = canvas()
        self.battery.pack(side=side)
        self.battery_value = tk.Label(self, font=FONT_BOLD, bg=bg)
        self.battery_value.pack(side=side, padx=(2, 16) if not tr.rtl else (16, 2))
        self.vci = canvas()
        self.vci.pack(side=side, padx=(0, 12) if not tr.rtl else (12, 0))
        self.internet = canvas()
        self.internet.pack(side=side)
        self.odo = tk.Label(self, font=FONT_BOLD, fg=ODO_FG, bg=bg)
        self.odo.pack(side=side, padx=(16, 0) if not tr.rtl else (0, 16))
        self.tips = {"battery": Tooltip(self.battery, rtl=tr.rtl),
                     "battery_value": Tooltip(self.battery_value, rtl=tr.rtl),
                     "vci": Tooltip(self.vci, rtl=tr.rtl),
                     "internet": Tooltip(self.internet, rtl=tr.rtl)}
        self.refresh()

    # what is shown, kept so tests can check it without looking at pixels
    @property
    def battery_color(self) -> str:
        return BATTERY_COLORS[battery_level(self.volts)]

    def set_battery(self, volts):
        self.volts = volts
        self.refresh()

    def set_vci(self, name: str | None):
        """name: the cable (or simulator) name when connected, else None."""
        self.vci_name = name
        self.refresh()

    def set_odometer(self, km):
        self.odometer = km
        self.refresh()

    def set_internet(self, online: bool | None):
        self.online = online
        self.refresh()

    def refresh(self):
        tr = self.tr
        color = self.battery_color
        draw_battery(self.battery, color)
        self.battery_value.configure(text=tr.ui(battery_text(self.volts, tr)), fg=color)
        draw_plug(self.vci, ON if self.vci_name else OFF, bool(self.vci_name))
        draw_globe(self.internet, ON if self.online else OFF, self.online)
        self.odo.configure(text=tr.ui(odometer_text(self.odometer, tr, self.prefs)))
        tips = header_tips(tr, self.volts, self.vci_name, self.online, self.protocol)
        for key, tip in self.tips.items():
            tip.text = tr.ui(tips["battery" if key == "battery_value" else key])
