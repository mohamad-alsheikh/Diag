"""The "Report details" window shown before a report is saved.

The technician fills in what they know: odometer (only when the car does not
report it), license plate, customer name and phone, technician, repair order
number and notes. Every field is optional and nothing is guessed. When the car
gave its odometer (OBD2 PID A6), that field shows the car's value and is locked.

Checking the values is done in report/details.py, so it can be tested without
a window. This file only lays out the fields (mirrored in Arabic).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..i18n import Translator
from ..report.details import TEXT_LIMITS, ReportDetails, form_values, validate

FIELDS = ("odometer", "plate", "customer_name", "customer_phone", "technician",
          "repair_order")
LABEL_KEYS = {"odometer": "report.odometer", "plate": "report.plate",
              "customer_name": "report.customer_name", "customer_phone": "report.customer_phone",
              "technician": "report.technician", "repair_order": "report.repair_order",
              "notes": "report.notes_title"}
ERROR_COLOR = "#b71c1c"
HINT_COLOR = "#5f6b76"


class ReportForm(tk.Toplevel):
    def __init__(self, parent, tr: Translator, details: ReportDetails,
                 car_odometer: float | None):
        super().__init__(parent)
        self.tr = tr
        self.car_odometer = car_odometer
        self.result: ReportDetails | None = None
        self.withdraw()
        self.title(tr("report.form_title"))
        self.transient(parent.winfo_toplevel())
        self.resizable(False, False)
        rtl = tr.rtl
        self.rtl = rtl
        sticky = "e" if rtl else "w"
        justify = "right" if rtl else "left"
        label_col, entry_col = (1, 0) if rtl else (0, 1)

        outer = ttk.Frame(self, padding=16)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text=tr.ui(tr("report.form_intro"), width=64),
                  justify=justify).pack(anchor=sticky, pady=(0, 10))
        grid = ttk.Frame(outer)
        grid.pack(fill="x")
        grid.columnconfigure(entry_col, weight=1)

        values = form_values(details, car_odometer)
        self.vars: dict[str, tk.StringVar] = {}
        self.entries: dict[str, ttk.Entry] = {}
        self.errors: dict[str, ttk.Label] = {}
        row = 0
        for field in FIELDS:
            ttk.Label(grid, text=tr.ui(tr(LABEL_KEYS[field]))).grid(
                row=row, column=label_col, sticky=sticky, padx=6, pady=(4, 0))
            var = tk.StringVar(value=values[field])
            entry = ttk.Entry(grid, textvariable=var, width=36, justify=justify)
            entry.grid(row=row, column=entry_col, sticky="ew", padx=6, pady=(4, 0))
            self.vars[field], self.entries[field] = var, entry
            row += 1
            if field == "odometer":
                locked = car_odometer is not None
                if locked:
                    entry.configure(state="readonly")
                hint = tr("report.form_odo_locked" if locked else "report.form_odo_typed")
                self.odo_hint = ttk.Label(grid, text=tr.ui(hint, width=48),
                                          foreground=HINT_COLOR, justify=justify)
                self.odo_hint.grid(row=row, column=entry_col, sticky=sticky, padx=6)
                row += 1
            err = ttk.Label(grid, text="", foreground=ERROR_COLOR, justify=justify)
            err.grid(row=row, column=entry_col, sticky=sticky, padx=6)
            err.grid_remove()
            self.errors[field] = err
            row += 1

        ttk.Label(grid, text=tr.ui(tr(LABEL_KEYS["notes"]))).grid(
            row=row, column=label_col, sticky=sticky + "n", padx=6, pady=(6, 0))
        self.notes = tk.Text(grid, width=36, height=4, wrap="word", font=("Segoe UI", 10))
        self.notes.tag_configure("dir", justify=justify)
        self.notes.insert("1.0", values["notes"], "dir")
        self.notes.grid(row=row, column=entry_col, sticky="ew", padx=6, pady=(6, 0))

        btns = ttk.Frame(outer)
        btns.pack(fill="x", pady=(14, 0))
        end = "left" if rtl else "right"
        cont = ttk.Button(btns, text=tr.ui(tr("report.form_continue")), command=self.submit)
        cancel = ttk.Button(btns, text=tr.ui(tr("report.form_cancel")), command=self.cancel)
        cancel.pack(side=end, padx=4)
        cont.pack(side=end, padx=4)
        self.bind("<Escape>", lambda e: self.cancel())
        self.protocol("WM_DELETE_WINDOW", self.cancel)

        first = "plate" if car_odometer is not None else "odometer"
        self.entries[first].focus_set()
        self.update_idletasks()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        self.geometry(f"+{px + max(0, (pw - w) // 2)}+{py + max(0, (ph - h) // 4)}")
        self.deiconify()

    @property
    def odometer_locked(self) -> bool:
        return str(self.entries["odometer"].cget("state")) == "readonly"

    def form(self) -> dict[str, str]:
        out = {f: self.vars[f].get() for f in FIELDS}
        out["notes"] = self.notes.get("1.0", "end-1c")[:TEXT_LIMITS["notes"]]
        return out

    def submit(self):
        details, errors = validate(self.form(), self.car_odometer)
        for field, label in self.errors.items():
            if field in errors:
                label.configure(text=self.tr.ui(self.tr(errors[field]), width=48))
                label.grid()
            else:
                label.grid_remove()
        if details is None:
            self.entries[next(f for f in FIELDS if f in errors)].focus_set()
            return
        self.result = details
        self._close()

    def cancel(self):
        self.result = None
        self._close()

    def _close(self):
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()

    def show(self) -> ReportDetails | None:
        self.grab_set()
        self.wait_window(self)
        return self.result


def ask_details(parent, tr: Translator, details: ReportDetails,
                car_odometer: float | None) -> ReportDetails | None:
    """Show the form; the new details, or None when cancelled."""
    return ReportForm(parent, tr, details, car_odometer).show()
