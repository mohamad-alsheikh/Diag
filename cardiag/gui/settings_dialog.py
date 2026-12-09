"""The Settings window (the gear button in the header).

Language, text size, units, the web search language, the live data interval
and the report folder. It only collects the choices: Save hands them to the
window (App.apply_settings), which checks, stores and applies them. Nothing
here talks to the car.

Safety choices are not settings on purpose: the battery check before a clear,
the clear confirmations and the question about the VIN in the PDF always stay.
"""

from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from ..i18n import LANGUAGES
from ..settings import FONT_SIZES, SEARCH_LANGS, UNIT_CHOICES

FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")
MUTED = "#6b7280"


class SettingsDialog(tk.Toplevel):
    def __init__(self, parent, tr, settings: dict, on_save):
        super().__init__(parent)
        self.tr, self.on_save = tr, on_save
        self.withdraw()
        self.title(tr("settings.title"))
        self.transient(parent.winfo_toplevel())
        self.resizable(False, False)
        rtl = tr.rtl
        self.start, self.end = ("right", "left") if rtl else ("left", "right")
        self.anchor = "e" if rtl else "w"
        self.label_col, self.value_col = (1, 0) if rtl else (0, 1)

        self.vars = {
            "language": tk.StringVar(value=settings.get("language")),
            "font_size": tk.StringVar(value=settings.get("font_size", "normal")),
            "distance": tk.StringVar(value=settings.get("distance", "km")),
            "temperature": tk.StringVar(value=settings.get("temperature", "C")),
            "pressure": tk.StringVar(value=settings.get("pressure", "kPa")),
            "search_lang": tk.StringVar(value=settings.get("search_lang", "en")),
            "live_interval": tk.StringVar(value=settings.get("live_interval", "0.2")),
        }
        self.report_dir = settings.get("report_dir") or ""

        outer = ttk.Frame(self, padding=18)
        outer.pack(fill="both", expand=True)
        self.grid = ttk.Frame(outer)
        self.grid.pack(fill="both", expand=True)
        self.grid.columnconfigure(self.value_col, weight=1)
        self.row = 0
        # language: the names as they are written in their own language
        self._choices("settings.language", "language",
                      [(k, LANGUAGES[k]) for k in LANGUAGES], raw=True)
        self._choices("settings.font_size", "font_size",
                      [(k, tr(f"settings.font.{k}")) for k in FONT_SIZES])
        self._heading("settings.units")
        for key, choices in UNIT_CHOICES.items():
            self._choices(f"settings.{key}", key,
                          [(c, tr(f"settings.{key}.{c}")) for c in choices])
        self._note("settings.units_note")
        self._choices("settings.search_lang", "search_lang",
                      [(k, tr(f"settings.search.{k}")) for k in SEARCH_LANGS])
        box = ttk.Spinbox(self.grid, from_=0.2, to=5.0, increment=0.1, width=6, font=FONT,
                          textvariable=self.vars["live_interval"])
        self.interval_box = box
        self._line("settings.live_interval", box)
        folder = ttk.Frame(self.grid)
        self.dir_var = tk.StringVar(value=self._dir_text())
        self.dir_button = ttk.Button(folder, text=tr.ui(tr("settings.report_dir_change")),
                                     command=self._pick_dir)
        self.dir_button.pack(side=self.start)
        ttk.Label(folder, textvariable=self.dir_var, font=FONT, foreground=MUTED).pack(
            side=self.start, padx=8)
        self._line("settings.report_dir", folder)
        self.error_var = tk.StringVar()
        ttk.Label(outer, textvariable=self.error_var, font=FONT_BOLD,
                  foreground="#b91c1c").pack(anchor=self.anchor, pady=(8, 0))

        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(12, 0))
        self.cancel_btn = ttk.Button(buttons, text=tr.ui(tr("dialog.cancel")),
                                     command=self.destroy)
        self.cancel_btn.pack(side=self.end, padx=4)
        self.save_btn = ttk.Button(buttons, text=tr.ui(tr("settings.save")), command=self.save)
        self.save_btn.pack(side=self.end, padx=4)
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self.save())

        self.update_idletasks()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        self.geometry(f"+{px + max(0, (pw - w) // 2)}+{py + max(0, (ph - h) // 4)}")
        self.deiconify()
        self.grab_set()
        self.save_btn.focus_set()

    # ---------------------------------------------------------------- layout
    def _label(self, key: str, bold=False):
        return ttk.Label(self.grid, text=self.tr.ui(self.tr(key)),
                         font=FONT_BOLD if bold else FONT)

    def _line(self, key: str, widget):
        sticky = "e" if self.tr.rtl else "w"
        self._label(key).grid(row=self.row, column=self.label_col, sticky=sticky,
                              padx=(0, 16) if not self.tr.rtl else (16, 0), pady=5)
        widget.grid(row=self.row, column=self.value_col, sticky=sticky, pady=5)
        self.row += 1

    def _heading(self, key: str):
        self._label(key, bold=True).grid(row=self.row, column=0, columnspan=2,
                                         sticky="e" if self.tr.rtl else "w", pady=(12, 2))
        self.row += 1

    def _note(self, key: str):
        ttk.Label(self.grid, text=self.tr.ui(self.tr(key), 70), font=("Segoe UI", 9),
                  foreground=MUTED, justify="right" if self.tr.rtl else "left").grid(
            row=self.row, column=0, columnspan=2, sticky="e" if self.tr.rtl else "w",
            pady=(0, 8))
        self.row += 1

    def _choices(self, label_key: str, var_key: str, options, raw=False):
        frame = ttk.Frame(self.grid)
        for value, text in options:
            ttk.Radiobutton(frame, text=text if raw else self.tr.ui(text), value=value,
                            variable=self.vars[var_key]).pack(side=self.start, padx=(0, 14)
                                                              if not self.tr.rtl else (14, 0))
        self._line(label_key, frame)

    # ---------------------------------------------------------------- actions
    def _dir_text(self) -> str:
        return self.report_dir or self.tr.ui(self.tr("settings.report_dir_none"))

    def _pick_dir(self):
        start = self.report_dir if os.path.isdir(self.report_dir) else str(Path.home())
        folder = filedialog.askdirectory(parent=self, initialdir=start,
                                         title=self.tr("settings.report_dir"))
        if folder:
            self.report_dir = os.path.normpath(folder)
            self.dir_var.set(self._dir_text())

    def values(self) -> dict:
        out = {k: v.get() for k, v in self.vars.items()}
        if self.report_dir:
            out["report_dir"] = self.report_dir
        return out

    def save(self):
        """Hand the choices to the window; it returns an error text, or None."""
        error = self.on_save(self.values())
        if error:
            self.error_var.set(self.tr.ui(error, 70))
            return
        self.grab_release()
        self.destroy()
