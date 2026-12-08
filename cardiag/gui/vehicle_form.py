"""The "Model and engine" window on step 2.

When NHTSA does not know the car (a European or Gulf car, say), the
technician picks the model from the make's list for that year, then the
engine from that model's list, or types the values. The lists come from the
vPIC file on this computer (vpic/catalog.py). Checking the values is done in
vehicle_ident.tech_ident(), so it can be tested without a window. This file
only lays out the fields (mirrored in Arabic).
"""

from __future__ import annotations

import logging
import sqlite3
import tkinter as tk
from tkinter import ttk

from ..i18n import Translator
from ..presentation import engine_option_text
from ..vehicle_ident import FORM_FIELDS, FUELS, VehicleIdent, form_values, tech_ident
from ..vpic.catalog import EngineOption, VpicCatalog
from .report_form import ERROR_COLOR, HINT_COLOR

log = logging.getLogger("cardiag.gui.vehicle_form")

ROWS = ("make", "year", "model", "engine", "size", "cylinders", "engine_code", "fuel")
FUEL_KEYS = tuple(FUELS)                 # "" first: not known


class VehicleForm(tk.Toplevel):
    def __init__(self, parent, tr: Translator, vin: str,
                 ident: VehicleIdent | None, make: str | None, year: int | None,
                 catalog: VpicCatalog | None = None):
        super().__init__(parent)
        self.tr = tr
        self.vin = vin
        self.catalog = catalog
        self.result: tuple[VehicleIdent | None] | None = None   # None: cancelled
        self.engines: list[EngineOption] = []
        self.withdraw()
        self.title(tr("ident.form_title"))
        self.transient(parent.winfo_toplevel())
        self.resizable(False, False)
        rtl = tr.rtl
        sticky = "e" if rtl else "w"
        self.sticky = sticky
        justify = "right" if rtl else "left"
        label_col, entry_col = (1, 0) if rtl else (0, 1)

        outer = ttk.Frame(self, padding=16)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text=tr.ui(tr("ident.form_intro"), width=64),
                  justify=justify).pack(anchor=sticky, pady=(0, 10))
        grid = ttk.Frame(outer)
        grid.pack(fill="x")
        grid.columnconfigure(entry_col, weight=1)

        values = form_values(ident, make, year)
        self.vars: dict[str, tk.StringVar] = {}
        self.widgets: dict[str, ttk.Widget] = {}
        self.errors: dict[str, ttk.Label] = {}
        self.fuel_labels = [tr(f"ident.fuel_{k or 'unknown'}") for k in FUEL_KEYS]
        row = 0
        for field in ROWS:
            ttk.Label(grid, text=tr.ui(tr(f"ident.f_{field}"))).grid(
                row=row, column=label_col, sticky=sticky, padx=6, pady=(4, 0))
            if field == "fuel":
                var = tk.StringVar(value=self.fuel_labels[FUEL_KEYS.index(values["fuel"])])
                widget = ttk.Combobox(grid, textvariable=var, values=self.fuel_labels,
                                      state="readonly", width=34, justify=justify)
            elif field == "model":
                var = tk.StringVar(value=values["model"])
                widget = ttk.Combobox(grid, textvariable=var, width=34, justify=justify)
                widget.bind("<<ComboboxSelected>>", lambda e: self.load_engines())
                widget.bind("<FocusOut>", lambda e: self.load_engines())
                widget.bind("<Return>", lambda e: self.load_engines())
            elif field == "engine":
                var = tk.StringVar()
                widget = ttk.Combobox(grid, textvariable=var, state="readonly",
                                      width=34, justify=justify)
                widget.bind("<<ComboboxSelected>>", lambda e: self.pick_engine())
            else:
                var = tk.StringVar(value=values[field])
                widget = ttk.Entry(grid, textvariable=var, width=36, justify=justify)
                if field in ("make", "year"):
                    widget.bind("<FocusOut>", lambda e: self.load_models())
                    widget.bind("<Return>", lambda e: self.load_models())
            widget.grid(row=row, column=entry_col, sticky="ew", padx=6, pady=(4, 0))
            self.vars[field], self.widgets[field] = var, widget
            row += 1
            if field == "engine":
                self.hint = ttk.Label(grid, text="", foreground=HINT_COLOR, justify=justify)
                self.hint.grid(row=row, column=entry_col, sticky=sticky, padx=6)
                self.hint.grid_remove()
                row += 1
            if field in ("year", "size", "cylinders"):
                err = ttk.Label(grid, text="", foreground=ERROR_COLOR, justify=justify)
                err.grid(row=row, column=entry_col, sticky=sticky, padx=6)
                err.grid_remove()
                self.errors[field] = err
                row += 1

        btns = ttk.Frame(outer)
        btns.pack(fill="x", pady=(14, 0))
        end = "left" if rtl else "right"
        save = ttk.Button(btns, text=tr.ui(tr("ident.save")), command=self.submit)
        cancel = ttk.Button(btns, text=tr.ui(tr("ident.cancel")), command=self.cancel)
        cancel.pack(side=end, padx=4)
        save.pack(side=end, padx=4)
        self.bind("<Escape>", lambda e: self.cancel())
        self.protocol("WM_DELETE_WINDOW", self.cancel)

        self._list_key = None
        self._engine_key = None
        self.load_models()
        self.widgets["model"].focus_set()
        self.update_idletasks()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        self.geometry(f"+{px + max(0, (pw - w) // 2)}+{py + max(0, (ph - h) // 4)}")
        self.deiconify()

    # ------------------------------------------------------------- lists
    def _year(self) -> int | None:
        try:
            year = int(self.vars["year"].get().strip())
        except ValueError:
            return None
        return year if 1980 <= year <= 2100 else None

    def _show_hint(self, key: str | None):
        if key:
            self.hint.configure(text=self.tr.ui(self.tr(key), width=48))
            self.hint.grid()
        else:
            self.hint.grid_remove()

    def load_models(self):
        """The make's models for the year (again when make or year change)."""
        make, year = self.vars["make"].get().strip(), self._year()
        if (make, year) == self._list_key:
            return
        self._list_key = (make, year)
        models: list[str] = []
        if self.catalog is not None and make:
            try:
                models = self.catalog.models_for(make, year)
            except sqlite3.Error:
                log.exception("Model list failed")
        self.widgets["model"].configure(values=models)
        self._engine_key = None
        self.load_engines()

    def load_engines(self):
        """The model's engines, plus "Other" to type them."""
        make, model = self.vars["make"].get().strip(), self.vars["model"].get().strip()
        key = (make, model, self._year())
        if key == self._engine_key:
            return
        self._engine_key = key
        self.engines = []
        if self.catalog is not None and make and model:
            try:
                self.engines = self.catalog.engines_for(make, model, self._year())
            except sqlite3.Error:
                log.exception("Engine list failed")
        lines = [engine_option_text(o, self.tr) for o in self.engines]
        lines.append(self.tr("ident.engine_other"))
        self.widgets["engine"].configure(values=[self.tr.ui(t) for t in lines])
        self.vars["engine"].set("")
        if self.catalog is None:
            self._show_hint("ident.lists_missing")
        elif not self.widgets["model"].cget("values"):
            self._show_hint("ident.lists_none")
        else:
            self._show_hint(None)

    def pick_engine(self):
        """Fill size, cylinders, engine code and fuel from the chosen line.
        "Other" leaves them for typing."""
        index = self.widgets["engine"].current()
        if not 0 <= index < len(self.engines):
            self.widgets["size"].focus_set()
            return
        option = self.engines[index]
        ident = VehicleIdent(vin="", source="", engine_model=option.engine_model,
                             displacement_l=option.displacement_l,
                             cylinders=option.cylinders, fuel=option.fuel,
                             electrification=option.electrification)
        values = form_values(ident, None, None)
        for field in ("size", "cylinders", "engine_code"):
            self.vars[field].set(values[field])
        self.vars["fuel"].set(self.fuel_labels[FUEL_KEYS.index(values["fuel"])])

    # ------------------------------------------------------------- result
    def form(self) -> dict[str, str]:
        out = {f: self.vars[f].get() for f in FORM_FIELDS if f != "fuel"}
        label = self.vars["fuel"].get()
        out["fuel"] = (FUEL_KEYS[self.fuel_labels.index(label)]
                       if label in self.fuel_labels else "")
        return out

    def submit(self):
        ident, errors = tech_ident(self.vin, self.form())
        for field, label in self.errors.items():
            if field in errors:
                label.configure(text=self.tr.ui(self.tr(errors[field]), width=48))
                label.grid()
            else:
                label.grid_remove()
        if errors:
            self.widgets[next(f for f in ROWS if f in errors)].focus_set()
            return
        self.result = (ident,)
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

    def show(self):
        self.grab_set()
        self.wait_window(self)
        return self.result


def ask_vehicle(parent, tr: Translator, vin: str, ident: VehicleIdent | None,
                make: str | None, year: int | None):
    """Show the window. Returns None when cancelled, else a 1-tuple with the
    technician's VehicleIdent, or (None,) when every field was left empty."""
    try:
        catalog = VpicCatalog()
    except (OSError, sqlite3.Error):
        catalog = None
    try:
        return VehicleForm(parent, tr, vin, ident, make, year, catalog).show()
    finally:
        if catalog is not None:
            catalog.close()
