"""Step 2 page, "Connect and identify": cable, protocol, Connect, battery,
the VIN (read from the car or typed), the vehicle facts and the brand check.

What the page shows comes from connect_flow.step_view(); this file only builds
and fills the widgets. The App owns the connection and does the work; the page
calls back into it (connect, read the VIN, continue, back).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..connect_flow import (ERROR, INFO, OK, STEPS, WARN, StepView, ecu_names_text,
                            step_view)
from ..i18n import LANGUAGES
from ..obd import PROTOCOLS
from ..presentation import ident_engine_text, ident_source_text
from ..vehicle_ident import PENDING
from ..vin import normalize_vin, vin_error
from .widgets import MUTED

FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")
LEVEL_COLOURS = {OK: ("#e8f5e9", "#1b5e20"), INFO: ("#e3f2fd", "#0d47a1"),
                 WARN: ("#fff8e1", "#7a4d00"), ERROR: ("#ffebee", "#b71c1c")}
STEP_DONE, STEP_NOW, STEP_LATER = "#2e7d32", "#1565c0", "#9e9e9e"


class ConnectPage:
    """Builds step 2 into the window. app is the App (it owns all state)."""

    def __init__(self, app, root):
        self.app = app
        self.view: StepView | None = None
        T, s, e, anchor = app.T, app.start, app.end, app.anchor
        rtl = app.rtl
        justify = "right" if rtl else "left"

        # ------------------------------------------------ bottom: status and buttons
        ttk.Label(root, textvariable=app.status_var, relief="sunken", anchor=anchor,
                  padding=(8, 3), font=FONT).pack(side="bottom", fill="x")
        bottom = ttk.Frame(root, padding=(12, 6, 12, 8))
        bottom.pack(side="bottom", fill="x")
        app.back_btn = ttk.Button(bottom, text=T("connect.back"), command=app.go_home)
        app.back_btn.pack(side=s)
        self.continue_btn = ttk.Button(bottom, text=T("connect.continue"), width=18,
                                       style="Accent.TButton", command=app.continue_to_main)
        self.continue_btn.pack(side=e)
        self.skip_btn = ttk.Button(bottom, text=T("connect.skip"),
                                   command=app.continue_without_vin)

        # ------------------------------------------------ header: steps, brand, language
        head = ttk.Frame(root, padding=(16, 8, 16, 2))
        head.pack(side="top", fill="x")
        langs = list(LANGUAGES)
        app.lang_combo = ttk.Combobox(head, state="readonly", width=9, font=FONT,
                                      values=[LANGUAGES[k] for k in langs])
        app.lang_combo.current(langs.index(app.tr.lang))
        app.lang_combo.bind("<<ComboboxSelected>>", lambda ev: app.change_language(
            langs[app.lang_combo.current()]))
        app.lang_combo.pack(side=e, anchor="n")
        ttk.Label(head, text=T("lang.label"), font=FONT).pack(side=e, anchor="n", padx=4)
        steps = ttk.Frame(head)
        steps.pack(side=s, anchor="n")
        order = list(enumerate(STEPS, 1))
        for n, key in order:
            colour = STEP_DONE if n < 2 else STEP_NOW if n == 2 else STEP_LATER
            font = ("Segoe UI", 10, "bold") if n == 2 else FONT
            ttk.Label(steps, text=T("connect.step_n", n=n, name=app.tr(key)), font=font,
                      foreground=colour).pack(side=s)
            if n < len(order):
                ttk.Label(steps, text=T("connect.step_sep"), foreground=STEP_LATER).pack(
                    side=s, padx=6)

        title = ttk.Frame(root, padding=(16, 2, 16, 6))
        title.pack(side="top", fill="x")
        ttk.Label(title, text=T("connect.title"), font=("Segoe UI Semibold", 18)).pack(
            anchor=anchor)
        ttk.Label(title, text=T("connect.brand", brand=app._brand_label()),
                  font=("Segoe UI Semibold", 13), foreground="#1565c0").pack(anchor=anchor)

        body = ttk.Frame(root, padding=(16, 4, 16, 4))
        body.pack(side="top", fill="both", expand=True)
        label_anchor = "ne" if rtl else "nw"

        # ------------------------------------------------ cable and protocol
        cable = ttk.Labelframe(body, text=T("connect.cable_section"), padding=(10, 4, 10, 6),
                               labelanchor=label_anchor)
        cable.pack(fill="x", pady=(0, 4))
        row1 = ttk.Frame(cable)
        row1.pack(fill="x")
        ttk.Label(row1, text=T("bar.interface"), font=FONT).pack(side=s)
        app.dev_combo = ttk.Combobox(row1, state="readonly", width=34, font=FONT,
                                     justify=justify)
        app.dev_combo.pack(side=s, padx=(4, 2))
        app.dev_combo.bind("<<ComboboxSelected>>",
                           lambda ev: setattr(app, "device_index", app.dev_combo.current()))
        app.refresh_btn = ttk.Button(row1, text=T("bar.refresh"), command=app.refresh_devices)
        app.refresh_btn.pack(side=s, padx=2)
        ttk.Label(row1, text=T("bar.protocol"), font=FONT).pack(
            side=s, padx=(0, 12) if rtl else (12, 0))
        app.proto_combo = ttk.Combobox(row1, state="readonly", width=22, font=FONT,
                                       values=[T("device.auto")] + [p.label for p in PROTOCOLS])
        app.proto_combo.current(app.protocol_index)
        app.proto_combo.bind("<<ComboboxSelected>>",
                             lambda ev: setattr(app, "protocol_index", app.proto_combo.current()))
        app.proto_combo.pack(side=s, padx=4)
        row2 = ttk.Frame(cable)
        row2.pack(fill="x", pady=(8, 0))
        app.connect_btn = ttk.Button(row2, text=T("bar.connect"), command=app.toggle_connect,
                                     style="Accent.TButton", width=16)
        app.connect_btn.pack(side=s)
        self.state_var = tk.StringVar()
        ttk.Label(row2, textvariable=self.state_var, font=FONT_BOLD).pack(side=s, padx=12)
        ttk.Label(row2, textvariable=app.batt_var, font=FONT_BOLD).pack(side=s, padx=12)
        app.batt_note_var = tk.StringVar()
        ttk.Label(row2, textvariable=app.batt_note_var, font=FONT_BOLD,
                  foreground="#b71c1c").pack(side=s)

        # ------------------------------------------------ VIN: from the car or typed
        vin = ttk.Labelframe(body, text=T("connect.vin_section"), padding=(10, 4, 10, 6),
                             labelanchor=label_anchor)
        vin.pack(fill="x", pady=(0, 4))
        vrow = ttk.Frame(vin)
        vrow.pack(fill="x")
        self.read_vin_btn = ttk.Button(vrow, text=T("connect.read_vin"), command=app.read_vin)
        self.read_vin_btn.pack(side=s)
        ttk.Label(vrow, text=T("connect.manual_label"), font=FONT).pack(side=s, padx=(16, 4))
        self.vin_entry_var = tk.StringVar(value=app.manual_vin or "")
        self.vin_entry = ttk.Entry(vrow, textvariable=self.vin_entry_var, width=24,
                                   font=("Consolas", 12))
        self.vin_entry.pack(side=s, padx=4)
        self.vin_entry.bind("<Return>", lambda ev: self.use_typed_vin())
        self.use_vin_btn = ttk.Button(vrow, text=T("connect.use_vin"),
                                      command=self.use_typed_vin)
        self.use_vin_btn.pack(side=s, padx=4)
        self.vin_hint_var = tk.StringVar(value=T("connect.manual_hint"))
        self.vin_hint = ttk.Label(vin, textvariable=self.vin_hint_var, font=FONT,
                                  foreground=MUTED)
        self.vin_hint.pack(anchor=anchor, pady=(2, 0))

        # ------------------------------------------------ vehicle facts
        car = ttk.Labelframe(body, text=T("connect.vehicle_section"), padding=(10, 2, 10, 4),
                             labelanchor=label_anchor)
        car.pack(fill="x", pady=(0, 4))
        grid = ttk.Frame(car)
        grid.pack(anchor=anchor)
        # two columns of four rows (mirrored in Arabic), so the page stays
        # short enough for the smallest window
        self.fields = {}
        columns = (("vin", "make", "year", "model"), ("engine", "ecu", "source", "ident"))
        for c, keys in enumerate(columns):
            key_col, val_col = (3 - 2 * c, 2 - 2 * c) if rtl else (2 * c, 2 * c + 1)
            for row, key in enumerate(keys):
                ttk.Label(grid, text=T(f"connect.f_{key}"), font=FONT_BOLD).grid(
                    row=row, column=key_col, sticky=anchor, padx=(10, 10), pady=0)
                var = tk.StringVar(value="-")
                font = ("Consolas", 13, "bold") if key == "vin" else FONT
                pad = (10, 30) if c == 0 and not rtl else (30, 10) if c == 0 else 10
                cell = grid
                if key == "model":
                    # the model, then the button for the "Model and engine" window
                    cell = ttk.Frame(grid)
                    cell.grid(row=row, column=val_col, sticky=anchor, padx=pad)
                    self.vehicle_btn = ttk.Button(cell, text=T("ident.choose"),
                                                  command=app.edit_vehicle)
                    ttk.Label(cell, textvariable=var, font=font).pack(side=s)
                    self.vehicle_btn.pack(side=s, padx=8)
                else:
                    ttk.Label(grid, textvariable=var, font=font).grid(
                        row=row, column=val_col, sticky=anchor, padx=pad)
                self.fields[key] = var

        # ------------------------------------------------ the brand check / next step
        self.message = tk.Label(body, font=("Segoe UI", 11, "bold"), anchor=anchor,
                                justify=justify, padx=12, pady=5)
        self.message.pack(fill="x", pady=(4, 0))

    # ---------------------------------------------------------------- actions
    def use_typed_vin(self):
        app = self.app
        if self.view is not None and not self.view.manual_allowed:
            return
        text = self.vin_entry_var.get()
        error = vin_error(text)
        if error:
            self.vin_hint_var.set(app.T(error, count=len(normalize_vin(text))))
            self.vin_hint.configure(foreground="#b71c1c")
            return
        self.vin_hint_var.set(app.T("connect.manual_hint"))
        self.vin_hint.configure(foreground=MUTED)
        app.set_manual_vin(normalize_vin(text))

    # ---------------------------------------------------------------- refresh
    def refresh(self) -> StepView:
        """Fill the page from the App's state; returns what step_view() decided."""
        app = self.app
        connected = app.obd is not None
        app.check_ident()
        view = step_view(connected, app.info.get("vin"), app.manual_vin, app.choice,
                         vin_read=not app.vin_reading, vin_tried="vin" in app.info)
        self.view = view
        T, U = app.T, app.U

        if app.connecting:
            self.state_var.set(T("connect.state_connecting"))
        elif connected:
            self.state_var.set(T("connect.state_connected",
                                 protocol=app.info.get("protocol", "-")))
        else:
            self.state_var.set(T("connect.state_not_connected"))

        busy = app.connecting or app.closing or app.vin_reading
        self.read_vin_btn.configure(
            state="normal" if connected and not busy else "disabled",
            # blue while reading the VIN is the next thing to do
            style="Accent.TButton" if view.message_key == "connect.read_vin_next"
            else "TButton")
        manual = "normal" if view.manual_allowed else "disabled"
        self.vin_entry.configure(state=manual)
        self.use_vin_btn.configure(state=manual)
        if not view.manual_allowed:
            self.vin_hint_var.set(T("connect.manual_off"))
            self.vin_hint.configure(foreground=MUTED)

        lang = app.tr.lang
        unknown = T("connect.unknown")
        self.fields["vin"].set(view.vin or "-")
        self.fields["make"].set(U(view.make_names.get(lang) or view.make) if view.make
                                else (unknown if view.vin else "-"))
        ident = app.vehicle_ident()
        if ident is not None and ident.vin != view.vin:
            ident = None                     # e.g. the car's VIN after Disconnect
        year = (ident.year if ident else None) or view.year
        self.fields["year"].set(str(year) if year else (unknown if view.vin else "-"))
        self.fields["model"].set(U(ident.model) if ident and ident.model
                                 else (unknown if view.vin else "-"))
        engine = ident_engine_text(ident, app.tr)
        self.fields["engine"].set(U(engine) if engine else (unknown if view.vin else "-"))
        self.fields["ident"].set(U(ident_source_text(app.ident_state if view.vin else None,
                                                     app.tr, ident)))
        # the technician can choose the model and engine (or change NHTSA's)
        # once there is a VIN and the lookup has ended
        can_edit = bool(view.vin) and app.ident_state != PENDING and not busy
        self.vehicle_btn.configure(text=T("ident.edit" if ident else "ident.choose"),
                                   state="normal" if can_edit else "disabled")
        ecu = ecu_names_text(app.info) if connected else None
        self.fields["ecu"].set(U(ecu) if ecu else (T("vehicle.not_reported") if connected
                                                     else "-"))
        self.fields["source"].set(T(f"connect.src_{view.source}") if view.source else "-")

        if view.message_key:
            brand = app._brand_label()
            text = app.tr(view.message_key, brand=brand)
            if view.message_key == "connect.wrong_brand" and view.make:
                text += "\n" + app.tr("connect.vin_belongs",
                                      make=view.make_names.get(lang) or view.make)
            bg, fg = LEVEL_COLOURS[view.level]
            self.message.configure(text=U(text, 120), bg=bg, fg=fg)
            self.message.pack(fill="x", pady=(4, 0))
        else:
            self.message.pack_forget()

        self.continue_btn.configure(state="normal" if view.can_continue and not busy
                                    else "disabled")
        if view.offer_skip and not busy:
            self.skip_btn.pack(side=app.end, padx=8)
        else:
            self.skip_btn.pack_forget()
        return view
