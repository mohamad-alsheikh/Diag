"""Desktop GUI (tkinter, which comes with Python).

All talking to the car happens on one background 'worker' thread so the window
never freezes. Results come back to the window through a queue.

All text comes from cardiag/i18n/<lang>.json. In Arabic the layout is mirrored
(right-to-left): labels, buttons, table columns and tabs start on the right.
Changing the language rebuilds the window from the data already read.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
import tkinter as tk
import webbrowser
from collections import deque
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, ttk
from tkinter.scrolledtext import ScrolledText

from .. import __version__
from ..applog import LOG_DIR, setup_logging
from ..erase import apply_result, plan_quick_erase, run_quick_erase
from ..brand_index import load_brand_index
from ..i18n import LANGUAGES, Translator
from ..diag import NOT_SCANNED, BrandDataError, ModuleResult, load_brand, rescan_module
from ..j2534 import PYTHON_BITS, J2534Error, list_devices
from ..j2534 import constants as J2534
from ..obd import PIDS, PROTOCOLS, ObdClient, ObdCommunicationError, ObdError
from ..presentation import (battery_no_power, convert_value, battery_text, car_info_text, clear_explanation,
                            format_value, gearbox_text, is_number, live_pids_for,
                            module_label, path_text, pid_name,
                            quick_erase_body, quick_erase_result_body, unit_clear_body,
                            shown_unit, unit_name, vehicle_name)
from ..quickscan import (BUSY_STATES, COMPLETE, CONNECTED, CONNECTING, DISCONNECTED, FAILED,
                         IDENTIFY, IDENTIFYING, MODULES, PARTIAL, SCANNING,
                         ScanSummary, SessionStatus, build_summary,
                         progress_fraction, run_quick_scan, scan_outcome, scan_steps,
                         status_texts)
from ..report import ReportError, SessionSnapshot, build_report, default_filename, write_pdf
from ..netcheck import InternetChecker, is_online
from ..report.details import ReportDetails
from ..settings import UNIT_CHOICES, font_factor, load_settings, save_settings
from ..sim import SimulatedCanBus
from ..vehicle_ident import PENDING, identify_offline
from ..vin import detect_brand, make_for_vin, year_from_vin
from ..websearch import GOOGLE, YOUTUBE, search_query, search_url, vehicle_for_search
from . import dialogs
from .autoscan_page import AutoScanPage
from .home import BG as HOME_BG
from .home import BrandHome
from .connect_page import ConnectPage
from .settings_dialog import SettingsDialog
from .side_menu import SideMenu
from .status_icons import StatusIcons
from .units_page import AUTO_SCAN, CODES, LIVE, UNITS, UnitsPage
from .report_form import ask_details
from .vehicle_form import ask_vehicle
from .validation import (battery_voltage_warning, clear_result_text,
                         j2534_discovery_notice, live_data_loss_check_due,
                         parse_poll_interval, report_error_message,
                         translated_error_message)
from .widgets import MUTED, LiveGraph

log = logging.getLogger("cardiag.gui")

COMMON_PIDS = [0x0C, 0x0D, 0x05, 0x04, 0x11, 0x06, 0x07, 0x08, 0x09, 0x0B,
               0x0F, 0x10, 0x0E, 0x42, 0x5C, 0x2F, 0x46, 0x33]
GRAPH_DEFAULTS = [0x0C, 0x05]          # RPM and coolant temperature, when picked
FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")
WARNING_RED = "#b71c1c"


class Worker(threading.Thread):
    """Runs jobs one after another, away from the window thread."""

    def __init__(self, ui_queue: queue.Queue):
        super().__init__(daemon=True)
        self.jobs: queue.Queue = queue.Queue()
        self.ui = ui_queue
        self.busy = False

    def submit(self, fn, on_ok=None, on_err=None):
        self.jobs.put((fn, on_ok, on_err))

    def run(self):
        while True:
            fn, on_ok, on_err = self.jobs.get()
            self.busy = True
            try:
                res = fn()
                if on_ok:
                    self.ui.put((on_ok, res))
            except Exception as e:
                log.exception("Job failed")
                if on_err:
                    self.ui.put((on_err, e))
            finally:
                self.busy = False


class QueueLogHandler(logging.Handler):
    def __init__(self, app: "App"):
        super().__init__(logging.INFO)
        self.app = app

    def emit(self, record):
        # runs on the worker thread: must not touch Tk objects, only plain values
        if record.name in ("cardiag.traffic", "cardiag.isotp") and not self.app.show_raw_flag:
            return
        try:
            line = f"{time.strftime('%H:%M:%S')} {record.name.split('.')[-1]:>9}  {record.getMessage()}"
        except Exception:
            return
        self.app.ui_queue.put((self.app._append_log, line))


class App:
    # the internet icon's check (netcheck.is_online: a TCP connect, nothing sent);
    # tests replace it so they never go online
    internet_check = staticmethod(is_online)

    def __init__(self, root: tk.Tk, settings: dict | None = None):
        self.root = root
        self.settings = settings if settings is not None else load_settings()
        self.tr = Translator(self.settings.get("language"))
        # Tk's own point-to-pixel factor (from the screen's DPI); the text
        # size setting multiplies it, so every font in points follows
        self.base_scaling = float(self.root.tk.call("tk", "scaling"))
        self._apply_font_size()
        self.ui_queue: queue.Queue = queue.Queue()
        self.worker = Worker(self.ui_queue)
        self.worker.start()
        self.online: bool | None = None          # internet icon; None until checked
        self.net_checker: InternetChecker | None = None

        # connection / work state
        self.bus = None
        self.obd: ObdClient | None = None
        self.live_stop = threading.Event()
        self.live_running = False
        self.clear_pending = False
        self.closing = False
        self.connecting = False
        self.report_busy = False
        self.unit_reading = False
        self.settings_dialog = None
        self.close_timeout_id = None
        self.report_details = ReportDetails()   # typed before saving; kept for the session
        self.scan_time: datetime | None = None   # when the last Quick Scan ended
        self.ui_poll_after_id = None
        self.devices = []
        self.device_index = None
        self.protocol_index = 0
        self.show_raw_flag = False   # copy of the checkbox that background threads may read

        # data read from the car (kept when the language changes)
        self.info: dict = {}
        self.iface_label: str | None = None
        self.iface_is_sim = False
        self.dtcs: list | None = None
        self.live_pids: list[int] = []
        self.live_selection: list[int] | None = None
        self.live_values: dict[int, object] = {}
        self.live_time: datetime | None = None
        self.live_stats: dict[int, list] = {}
        self.graph_keys: list[int | None] = [None, None]
        self.log_lines: deque[str] = deque(maxlen=1500)
        self.status_text = ""

        # module scan (UDS / KWP on CAN)
        self.module_results: list[ModuleResult] | None = None
        self.scan_stop = threading.Event()

        # Quick Scan and the session status bar
        self.session = SessionStatus(DISCONNECTED)
        self.quick_running = False
        self.back_after_quick = False
        self.obd_error_key: str | None = None    # why the last OBD2 code read failed
        self.selected_system: str | None = None  # Auto scan selection (SystemRow.key)
        self.open_unit: str | None = None        # the control unit open on its page, if any
        self.unit_section = CODES                # its section: info, codes or live
        self.unit_from = UNITS                   # where its Back returns: units or auto_scan
        self.live_ecu: int | None = None         # the OBD2 unit live data reads (None: engine)
        self.scan_progress: float | None = None  # Quick Scan progress, 0..1

        # The brand screen comes first. choice is the picked brand (None for
        # Generic OBD2); brand holds its module data, only for a ready brand.
        # Screens: "home" (1 Brand), "connect" (2 Connect and identify) and
        # "main" (3 Diagnose). manual_vin is a VIN typed on step 2.
        self.screen = "home"
        self.choice = None
        self.brand = None
        self.auto_detect = False     # Auto Detect picked: the VIN decides the brand
        self.connect_page: ConnectPage | None = None
        self.manual_vin: str | None = None
        self.vin_reading = False
        # What NHTSA knows about the VIN in use (model, engine): looked up on
        # its own thread each time the VIN changes. ident_state is a
        # vehicle_ident status, None without a VIN.
        self.ident_vin: str | None = None
        self.ident = None
        self.ident_state: str | None = None
        # model and engine the technician entered (session only, never saved)
        self.tech_ident = None
        try:
            self.brand_entries = load_brand_index()
        except BrandDataError as e:
            log.error("Brand list could not be loaded: %s", e)
            self.brand_entries = ()

        root.minsize(980, 620)
        if not root.winfo_viewable():
            root.geometry("1220x780")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Escape>", self._on_escape)
        logging.getLogger("cardiag").addHandler(QueueLogHandler(self))
        self.devices = list_devices()
        self._build_ui()
        self._set_status(j2534_discovery_notice(len(self.devices), self.tr)
                         or self.tr("status.not_connected"))
        log.info("Python is %d-bit. Found %d J2534 device(s).", PYTHON_BITS, len(self.devices))
        for d in self.devices:
            if not d.loadable:
                log.warning("%s: %s", d.name, d.problem)
        self.ui_poll_after_id = self.root.after(50, self._poll_ui)

    # ================================================================== helpers
    def T(self, key: str, **kw) -> str:
        """Translated text, ready for a widget (right-to-left marks in Arabic)."""
        return self.tr.ui(self.tr(key, **kw))

    def U(self, text, width: int | None = None) -> str:
        """Any text (e.g. a value or a module name) ready for a widget."""
        return self.tr.ui(str(text), width)

    @property
    def rtl(self) -> bool:
        return self.tr.rtl

    @property
    def start(self) -> str:
        return "right" if self.rtl else "left"

    @property
    def end(self) -> str:
        return "left" if self.rtl else "right"

    @property
    def anchor(self) -> str:
        return "e" if self.rtl else "w"

    def _set_status(self, text: str):
        self.status_text = text
        if hasattr(self, "status_var"):
            self.status_var.set(self.U(text))

    def _make_tree(self, parent, columns, height=None, style=None, selectmode="browse"):
        """columns: list of (id, heading_key, width, kind, stretch); kind 'text'/'num'.
        In Arabic the column order is mirrored so the first column is on the right."""
        ids = [c[0] for c in columns]
        kw = {"columns": ids, "show": "headings", "selectmode": selectmode}
        if height:
            kw["height"] = height
        if style:
            kw["style"] = style
        tree = ttk.Treeview(parent, **kw)
        for cid, key, width, kind, stretch in columns:
            if self.rtl:
                anchor = "e"
            else:
                anchor = "e" if kind == "num" else "w"
            if kind == "center":
                anchor = "center"
            tree.heading(cid, text=self.T(key), anchor=anchor)
            tree.column(cid, width=self.px(width), anchor=anchor, stretch=stretch)
        tree["displaycolumns"] = list(reversed(ids)) if self.rtl else ids
        return tree

    def _row(self, *values):
        return [self.U(v) for v in values]

    # ================================================================== layout
    def _build_ui(self):
        for child in self.root.winfo_children():
            child.destroy()
        self.root.title(self.tr("app.title", version=__version__))
        style = ttk.Style()
        style.configure("TNotebook", tabposition="ne" if self.rtl else "nw")
        style.configure("TNotebook.Tab", font=("Segoe UI", 10), padding=(12, 4))
        style.configure("Treeview", font=FONT, rowheight=self.px(24))
        style.configure("Treeview.Heading", font=FONT_BOLD)
        style.configure("Live.Treeview", font=("Segoe UI", 11), rowheight=self.px(28))
        style.configure("Accent.TButton", font=FONT_BOLD)

        self.show_raw = tk.BooleanVar(value=self.show_raw_flag)
        self.show_raw.trace_add("write", lambda *_: setattr(
            self, "show_raw_flag", bool(self.show_raw.get())))
        self.status_var = tk.StringVar(value=self.U(self.status_text))
        self.batt_var = tk.StringVar()

        if self.screen == "home":
            self._build_home()
            return
        if self.screen == "connect":
            self.connect_page = ConnectPage(self, self.root)
            self._fill_device_combo()
            self._restore_connect()
            return
        self.connect_page = None
        self._build_connection_bar()
        self._build_mode_note()
        self._build_session_bar()
        self._build_action_bar()
        self._build_body()
        self._restore_state()
        self._set_session(self.session)

    # ---------------------------------------------------------------- session bar
    SESSION_COLORS = {
        DISCONNECTED: ("#e5e7eb", "#374151"), CONNECTING: ("#dbeafe", "#1e40af"),
        CONNECTED: ("#dbeafe", "#1e40af"), IDENTIFYING: ("#dbeafe", "#1e40af"),
        SCANNING: ("#dbeafe", "#1e40af"), COMPLETE: ("#dcfce7", "#166534"),
        PARTIAL: ("#fef3c7", "#92400e"), FAILED: ("#fee2e2", "#991b1b"),
    }

    def _build_session_bar(self):
        """The bottom line: the session state, what is happening and what to
        do next, then the last action on the other side."""
        bar = tk.Frame(self.root, bg="#f8fafc", highlightthickness=1,
                       highlightbackground="#d9dee7")
        bar.pack(side="bottom", fill="x")
        s, e = self.start, self.end
        self.session_chip = tk.Label(bar, font=FONT_BOLD, padx=8, pady=1)
        self.session_chip.pack(side=s, padx=6, pady=3)
        self.session_msg = tk.StringVar()
        self.session_next = tk.StringVar()
        tk.Label(bar, textvariable=self.status_var, font=FONT, bg="#f8fafc", fg=MUTED,
                 anchor=self.anchor).pack(side=e, padx=8)
        tk.Label(bar, textvariable=self.session_msg, font=FONT_BOLD, bg="#f8fafc",
                 anchor=self.anchor).pack(side=s)
        tk.Label(bar, textvariable=self.session_next, font=FONT, bg="#f8fafc", fg=MUTED,
                 anchor=self.anchor).pack(side=s, padx=10)

    def _set_session(self, status: SessionStatus):
        self.session = status
        if self.screen != "main" or not hasattr(self, "session_chip"):
            return
        message, nxt = status_texts(status, self.tr)
        bg, fg = self.SESSION_COLORS[status.state]
        self.session_chip.configure(text=self.T(f"session.chip.{status.state}"), bg=bg, fg=fg)
        self.session_msg.set(self.U(message))
        self.session_next.set(self.U(self.tr("session.next_label", action=nxt)))
        self._set_connected(self.obd is not None)

    # ---------------------------------------------------------------- brand screen
    def _build_home(self):
        """First screen: pick the car brand (or Generic OBD2)."""
        page = tk.Frame(self.root, bg=HOME_BG)
        page.pack(fill="both", expand=True)
        head = tk.Frame(page, bg=HOME_BG)
        head.pack(fill="x", padx=24, pady=(18, 4))
        s, e = self.start, self.end
        self.settings_btn = self._settings_button(head)
        self.settings_btn.pack(side=e, anchor="n")
        titles = tk.Frame(head, bg=HOME_BG)
        titles.pack(side=s, fill="x", expand=True)
        tk.Label(titles, text=self.T("home.title"), font=("Segoe UI Semibold", 20),
                 bg=HOME_BG, fg="#111827").pack(anchor=self.anchor)
        tk.Label(titles, text=self.T("home.subtitle"), font=("Segoe UI", 10),
                 bg=HOME_BG, fg=MUTED).pack(anchor=self.anchor)
        self.home = BrandHome(page, self.tr, self.brand_entries, self.choose_brand,
                              self.choose_auto)
        self.home.pack(fill="both", expand=True)

    def _brand_label(self) -> str:
        if self.choice:
            return self.choice.name(self.tr.lang)
        return self.tr("home.auto" if self.auto_detect and self.screen == "connect"
                       else "home.generic")

    def _build_mode_note(self):
        """In generic OBD2 mode, say what the app can do for this car."""
        if self.brand is not None:
            return
        text = (self.tr("home.coming_soon", brand=self._brand_label()) if self.choice
                else self.tr("home.generic_note"))
        tk.Label(self.root, text=self.U(text, 150), font=FONT, bg="#fff8e1", fg="#7a4d00",
                 anchor=self.anchor, justify="right" if self.rtl else "left",
                 padx=10, pady=5).pack(side="top", fill="x", padx=8, pady=(2, 0))

    FOOTER_BG = "#eef2f7"

    def _build_action_bar(self):
        """Bottom of step 3, one row: the car ("VIN: ..." and "Info: make /
        model / engine / year") on the start side, the buttons on the end
        side. Report, Quick Erase, Fault Scan and Enter System belong to the
        Auto scan page and are shown only there (Stop takes Fault Scan's place
        while a scan runs); Back (Esc) is on every page."""
        bg = self.FOOTER_BG
        bar = tk.Frame(self.root, bg=bg, highlightthickness=1, highlightbackground="#d9dee7")
        bar.pack(side="bottom", fill="x", padx=8, pady=(2, 4))
        s, e = self.start, self.end
        style = ttk.Style()
        style.configure("Footer.TButton", font=("Segoe UI", 11, "bold"), padding=(10, 10))
        # the buttons are packed first: on a narrow window the car info is cut, not them
        buttons = tk.Frame(bar, bg=bg)
        buttons.pack(side=e, padx=(4, 6) if not self.rtl else (6, 4), pady=5)
        self.page_buttons = tk.Frame(buttons, bg=bg)
        self.info_vars = {k: tk.StringVar(value="-") for k in
                          ("vin", "brand", "year", "protocol", "battery", "mil", "interface")}
        info = self.footer_info = tk.Frame(bar, bg=bg)
        self.footer_bar, self.footer_buttons = bar, buttons
        info.pack(side=s, fill="x", expand=True, padx=(10, 4) if not self.rtl else (4, 10))
        # "VIN: ..." with "Info: ..." under it
        car = tk.Frame(info, bg=bg)
        car.pack(side=s, padx=(0, 12) if not self.rtl else (12, 0))
        self.footer_vin = tk.Label(car, textvariable=self.info_vars["vin"],
                                   font=("Segoe UI", 10), bg=bg)
        self.footer_vin.pack(side="top", anchor=self.anchor)
        self.footer_car = tk.Label(car, textvariable=self.info_vars["brand"],
                                   font=("Segoe UI", 10), fg="#334155", bg=bg)
        self.footer_car.pack(side="top", anchor=self.anchor)
        self._footer_texts()
        specs = [("report_btn", "action.report", self.save_report),
                 ("erase_btn", "action.quick_erase", self.quick_erase),
                 ("quick_btn", "action.fault_scan", self.quick_scan),
                 ("stop_btn", "session.stop", self.stop_scan),
                 ("enter_btn", "action.enter", self.enter_system)]
        for name, key, command in specs:
            b = ttk.Button(self.page_buttons, text=self.T(key), command=command, width=12,
                           style="Footer.TButton")
            if name != "stop_btn":          # shown in Fault Scan's place while scanning
                b.pack(side=s, padx=3)
            setattr(self, name, b)
        # an open control unit: Erase, Read, Search Google, Search YouTube
        self.unit_buttons = tk.Frame(buttons, bg=bg)
        unit_specs = [("unit_erase_btn", "unitpage.erase", lambda: self.clear_unit_codes()),
                      ("unit_read_btn", "unitpage.read", lambda: self.read_unit_codes()),
                      ("google_btn", "search.google", lambda: self._web_search("unit", GOOGLE)),
                      ("youtube_btn", "search.youtube", lambda: self._web_search("unit", YOUTUBE))]
        for name, key, command in unit_specs:
            b = ttk.Button(self.unit_buttons, text=self.T(key), command=command, width=14,
                           style="Footer.TButton")
            b.pack(side=s, padx=3)
            setattr(self, name, b)
        # the code picked in the open unit's table; the two search buttons use it
        self.unit_search = {"code": None, "buttons": (self.google_btn, self.youtube_btn)}
        self.esc_btn = ttk.Button(buttons, text=self.T("action.esc"), command=self.go_connect,
                                  width=12, style="Footer.TButton")
        self.esc_btn.pack(side=s, padx=3)
        self.back_btn = self.esc_btn
        self._show_page_buttons("auto_scan")
        self.footer_wrapped = False
        bar.bind("<Configure>", lambda e: self._fit_footer())

    def _queue_fit_footer(self):
        """Fit the footer once the window is idle (one pending call at most,
        cancelled when the window closes)."""
        if getattr(self, "fit_footer_id", None) is None:
            self.fit_footer_id = self.root.after_idle(self._fit_footer_now)

    def _fit_footer_now(self):
        self.fit_footer_id = None
        self._fit_footer()

    def _fit_footer(self):
        """Keep the VIN and the car in one piece: if they do not fit next to
        the buttons, they move to their own line above them."""
        if not hasattr(self, "footer_bar") or not self.footer_bar.winfo_exists():
            return
        width = self.footer_bar.winfo_width()
        if width <= 1:
            return
        info, s = self.footer_info, self.start
        car = sum(w.winfo_reqwidth() + 12 for w in info.winfo_children())
        # measured from the buttons shown now (the frame's own size updates later)
        shown = [self.esc_btn] + [f for f in (self.page_buttons, self.unit_buttons)
                                  if f.winfo_manager()]
        room = width - sum(w.winfo_reqwidth() + 8 for w in shown) - 40
        wrap = room < car
        if wrap != self.footer_wrapped:
            self.footer_wrapped = wrap
            info.pack_forget()
            if wrap:
                info.pack(side="top", fill="x", padx=10, pady=(4, 0), before=self.footer_buttons)
            else:
                info.pack(side=s, fill="x", expand=True, after=self.footer_buttons,
                          padx=(10, 4) if not self.rtl else (4, 10))

    def _show_page_buttons(self, which: str | None):
        """The footer's buttons before Back (Esc): the Auto scan ones
        ("auto_scan"), an open unit's ones ("unit"), or none."""
        for key, frame in (("auto_scan", self.page_buttons), ("unit", self.unit_buttons)):
            if key == which and not frame.winfo_manager():
                frame.pack(side=self.start, before=self.esc_btn)
            elif key != which and frame.winfo_manager():
                frame.pack_forget()
        self._queue_fit_footer()      # after the buttons are measured again

    def _car_facts(self):
        """(make, ident, year): the brand picked on step 1 (or the make from
        the VIN when NHTSA knows the car), the model and engine, the year."""
        vin = self.vehicle_vin()
        year = year_from_vin(vin)
        make = self._brand_label()
        ident = self.vehicle_ident()
        if ident is not None:
            found = make_for_vin(vin)
            make = found.name(self.tr.lang) if found and not found.shared else make
            year = ident.year or year
        return make, ident, year

    def _vehicle_line(self) -> str:
        """'Toyota 2002', or 'Toyota Camry 2018' when the model is known."""
        make, ident, year = self._car_facts()
        brand = vehicle_name(make, ident.model if ident else None) or make
        return self.tr("autoscan.vehicle", brand=brand, year=year) if year else brand

    def _footer_texts(self):
        """The footer's 'VIN: ...' and 'Info: make / model / engine / year'."""
        if not hasattr(self, "info_vars"):
            return
        vin = self.vehicle_vin()
        if vin and not self.info.get("vin"):
            vin = self.tr("vehicle.vin_typed", vin=vin)
        self.info_vars["vin"].set(self.U(self.tr(
            "footer.vin", vin=vin or self.tr("vehicle.not_reported"))))
        self.info_vars["brand"].set(self.U(self.tr(
            "footer.info", car=car_info_text(*self._car_facts(), self.tr))))
        self._queue_fit_footer()

    def _page_title(self) -> str:
        """The last part of the header's path: the page (or the open unit)."""
        if not hasattr(self, "nb"):
            return ""
        current = self.nb.select()
        if current == str(self.units_tab):
            if self.open_unit is not None:
                # where it was opened > the unit > the section (the short
                # name: the full one would push the section out of the header)
                row = self.units_page.rows.get(self.open_unit)
                name = row.name if row else ""
                where = "menu.auto_scan" if self.unit_from == AUTO_SCAN else "menu.units"
                return path_text([self.tr(where), name,
                                  self.tr(f"unitpage.menu.{self.unit_section}")], self.rtl)
            return self.tr("menu.units")
        if current == str(self.log_tab):
            return self.tr("menu.log")
        return self.tr("menu.auto_scan")

    def _refresh_path(self):
        """Header path: make > model and year (gearbox) > page."""
        if self.screen != "main" or not hasattr(self, "path_var"):
            return
        make, ident, year = self._car_facts()
        car = " ".join(str(p) for p in (ident.model if ident else None, year) if p)
        gear = gearbox_text(ident.transmission, self.tr) if ident else None
        if gear:
            car = f"{car} ({gear})" if car else gear
        self.path_var.set(self.U(path_text([make, car, self._page_title()], self.rtl)))

    def vehicle_ident(self):
        """Model and engine for the VIN in use: what the technician entered,
        else NHTSA's result, else None."""
        vin = self.vehicle_vin()
        for ident in (self.tech_ident, self.ident):
            if ident is not None and ident.vin == vin:
                return ident
        return None

    def edit_vehicle(self):
        """Step 2 button: the "Model and engine" window. What the technician
        saves replaces NHTSA's values for this VIN until step 1."""
        vin = self.vehicle_vin()
        if not vin or self.closing:
            return
        # NHTSA's lists use English make names
        make = make_for_vin(vin)
        make_name = (make.name("en") if make and not make.shared
                     else self.choice.name("en") if self.choice else None)
        answer = ask_vehicle(self.root, self.tr, vin, self.vehicle_ident(),
                             make_name, year_from_vin(vin))
        if answer is None or self.closing:
            return
        self.tech_ident = answer[0]
        log.info("Model and engine entered by the technician: %s",
                 "saved" if answer[0] else "removed")
        if self.screen == "connect" and self.connect_page:
            self.connect_page.refresh()

    def check_ident(self):
        """Start the NHTSA lookup when the VIN in use has changed. The lookup
        reads a file on this computer (no car traffic, no internet), on its
        own thread; the result comes back through ui_queue."""
        vin = self.vehicle_vin()
        if vin == self.ident_vin:
            return
        self.ident_vin, self.ident = vin, None
        self.ident_state = PENDING if vin else None
        if not vin:
            return

        def run():
            result = identify_offline(vin)
            self.ui_queue.put((self._ident_done, (vin, result)))
        threading.Thread(target=run, name="vin-ident", daemon=True).start()

    def _ident_done(self, arg):
        vin, result = arg
        if vin != self.ident_vin or self.closing:
            return
        self.ident_state, self.ident = result.status, result.ident
        log.info("VIN lookup in the NHTSA database: %s", result.status)
        if self.screen == "connect" and self.connect_page:
            self.connect_page.refresh()
        elif self.screen == "main" and hasattr(self, "info_vars"):
            self._footer_texts()
            self._refresh_path()

    def choose_brand(self, entry):
        """A tile was picked. A ready brand opens the full app with its module
        data; any other brand (or Generic OBD2) opens in generic OBD2 mode."""
        if self.screen != "home":
            return
        self.auto_detect = False
        self._set_brand(entry)
        self.screen = "connect"
        self._build_ui()

    def _set_brand(self, entry):
        self.choice, self.brand = entry, None
        if entry is not None and entry.ready:
            try:
                self.brand = load_brand(entry.brand_file)
            except BrandDataError as e:
                log.error("Brand data could not be loaded: %s", e)
        log.info("Brand chosen: %s (%s)", entry.key if entry else "generic",
                 "full" if self.brand else "generic OBD2")

    def choose_auto(self):
        """The Auto Detect tile: step 2 without a brand. The technician clicks
        Connect, then "Read VIN from car", as for any brand; the VIN then
        decides the brand."""
        if self.screen != "home":
            return
        self.auto_detect = True
        self._set_brand(None)
        self.screen = "connect"
        self._build_ui()

    def update_auto_brand(self):
        """Auto Detect, step 2: set the brand from the VIN in use."""
        if not self.auto_detect or self.screen != "connect":
            return
        vin = (self.info.get("vin") if self.obd else None) or self.manual_vin
        ident = self.vehicle_ident()
        make = ident.make if ident is not None and ident.vin == vin else None
        entry = detect_brand(vin, make, tiles=self.brand_entries)
        if entry == self.choice:
            return
        self._set_brand(entry)
        # results of a scan made as another brand do not belong to this one
        self.dtcs, self.obd_error_key, self.module_results = None, None, None
        self.selected_system, self.scan_progress, self.scan_time = None, None, None

    def go_home(self):
        """Step 2 -> step 1 (button or Esc): disconnects cleanly, then shows
        the brands. Step 3 goes back to step 2 instead (go_connect)."""
        if self.screen == "main":
            self.go_connect()
            return
        if self.screen != "connect" or self.closing:
            return
        if self.connecting or self.vin_reading:
            self._set_status(self.tr("connect.back_busy"))
            return
        if self.obd is not None or self.bus is not None:
            # the worker runs jobs in order: the brand screen is shown only
            # after the cable is closed and every earlier reply is handled
            self.disconnect(then=lambda _: self._show_home())
        else:
            self._show_home()

    def _show_home(self):
        if self.closing or self.screen != "connect":
            return
        self.info, self.dtcs, self.obd_error_key = {}, None, None
        self.session = SessionStatus(DISCONNECTED)
        self.module_results, self.live_ecu = None, None
        self.live_pids, self.live_selection, self.live_values = [], None, {}
        self.live_stats, self.live_time, self.graph_keys = {}, None, [None, None]
        self.choice, self.brand, self.manual_vin = None, None, None
        self.auto_detect = False
        self.selected_system, self.scan_progress, self.open_unit = None, None, None
        self.report_details, self.scan_time = ReportDetails(), None
        self.tech_ident = None
        self.screen = "home"
        self._build_ui()

    def go_connect(self):
        """Step 3 -> step 2 (button or Esc). The connection stays open.
        With a control unit open, Esc first goes back (tiles or Auto scan)."""
        if self.screen != "main" or self.closing:
            return
        if self.open_unit is not None and hasattr(self, "units_page"):
            self.close_unit_page()
            return
        if self.quick_running:
            # stop the Quick Scan first; step 2 opens when it has ended
            self.back_after_quick = True
            self.stop_scan()
            return
        if self.connecting or self.clear_pending or self.report_busy:
            self._set_status(self.tr("home.back_busy"))
            return
        self.stop_live()
        self.settings["live_interval"] = self.live_interval_var.get()
        # an empty job: step 2 is shown only after the replies of jobs that
        # are already queued (live data, codes) are handled on this screen
        self.screen = "leaving"
        self.worker.submit(lambda: None, lambda _: self._show_connect(),
                           lambda _: self._show_connect())

    def _show_connect(self):
        if self.closing:
            return
        self.screen = "connect"
        self._build_ui()
        self._set_status(self.tr("status.connected", protocol=self.info.get("protocol", "-"))
                         if self.obd else self.tr("status.not_connected"))

    def _on_escape(self, event=None):
        if self.screen == "home":
            self.home.clear_search()
        elif self.screen == "connect":
            self.go_home()
        elif self.screen == "main":
            self.go_connect()

    # ---------------------------------------------------------------- step 2
    def _restore_connect(self):
        self._set_connected(self.obd is not None)
        self._show_battery(self.info.get("battery") if self.obd else None,
                           known=self.obd is not None)

    def read_vin(self):
        """'Read VIN from car' on step 2. Connect does not read the VIN: the
        car's details show only after this button."""
        if not self.obd or self.vin_reading or self.screen != "connect":
            return
        self.vin_reading = True
        self.connect_page.refresh()
        self._set_status(self.tr("connect.reading_vin"))
        obd = self.obd

        def ok(vin):
            self.vin_reading = False
            if self.obd is not obd:
                return
            self.info["vin"] = vin
            self._set_status(self.tr("connect.vin_read_ok" if vin else "connect.no_vin"))
            if self.connect_page:
                self.connect_page.refresh()

        def err(e):
            self.vin_reading = False
            if self.connect_page:
                self.connect_page.refresh()
            self._error(e)
        self.worker.submit(obd.read_vin, ok, err)

    def set_manual_vin(self, vin: str):
        self.manual_vin = vin
        self._set_status(self.tr("connect.vin_typed"))
        if self.connect_page:
            self.connect_page.refresh()

    def continue_to_main(self):
        """Step 2 -> step 3. Needs a connection and a VIN (read or typed)
        that is not of another brand. There is no way on without a VIN."""
        if self.screen != "connect" or not self.connect_page:
            return
        view = self.connect_page.refresh()
        if self.connecting or self.vin_reading:
            return
        if not view.can_continue:
            return
        log.info("Step 3 opened (VIN check: %s)", view.check)
        self.screen = "main"
        self._build_ui()
        # the scan starts only when the technician presses Fault Scan
        self._set_status(self.tr("status.connected", protocol=self.info.get("protocol", "-")))

    def vehicle_vin(self) -> str | None:
        """The VIN in use: read from the car, else the one typed on step 2."""
        return self.info.get("vin") or self.manual_vin

    def _build_connection_bar(self):
        # One row: the battery, VCI and internet icons, and the language. The
        # cable, protocol and the Connect button are on step 2.
        row2 = ttk.Frame(self.root, padding=(8, 8, 8, 4))
        row2.pack(side="top", fill="x")
        s, e = self.start, self.end

        self.status_icons = StatusIcons(row2, self.tr, prefs=self.settings)
        self.status_icons.pack(side=s)
        # the path on the other side, before the language: make > car > page
        self.path_var = tk.StringVar()
        self._refresh_header()
        self._start_internet_check()
        self.settings_btn = self._settings_button(row2)
        self.settings_btn.pack(side=e)
        self.path_label = ttk.Label(row2, textvariable=self.path_var, font=("Segoe UI", 11),
                                    foreground="#1d4ed8")
        self.path_label.pack(side=e, padx=(0, 18) if not self.rtl else (18, 0))
        # packed last: on a narrow window this note is cut short, not the controls
        self.batt_note_var = tk.StringVar()
        ttk.Label(row2, textvariable=self.batt_note_var, font=FONT_BOLD,
                  foreground=WARNING_RED).pack(side=s, padx=10)

    def _build_body(self):
        """Side menu (start side) and the page it shows. The pages sit in a
        notebook whose tabs are hidden: the menu picks the page. Live data is
        a section of a control unit's page (the engine by default)."""
        body = ttk.Frame(self.root)
        body.pack(fill="both", expand=True, padx=8, pady=4)
        style = ttk.Style()
        style.layout("Pages.TNotebook.Tab", [])
        style.configure("Pages.TNotebook", borderwidth=0, tabmargins=0)
        nb = ttk.Notebook(body, style="Pages.TNotebook")
        self.nb = nb
        self.autoscan = AutoScanPage(nb, self)
        self.vehicle_tab = self.autoscan
        self.units_page = UnitsPage(nb, self)
        self.units_tab = self.units_page
        self._build_live_panel(self.units_page.live_host)
        self.log_tab = self._build_log_tab(nb)
        for frame, key in ((self.vehicle_tab, "menu.auto_scan"), (self.units_tab, "menu.units"),
                           (self.log_tab, "menu.log")):
            nb.add(frame, text=self.T(key))
        items = [("auto_scan", self.tr("menu.auto_scan"),
                  lambda: self.show_page("auto_scan"), "auto_scan"),
                 ("units", self.tr("menu.units"), lambda: self.show_page("units"), "units"),
                 ("live", self.tr("menu.live"), lambda: self.show_page("live"), "live")]
        bottom = [("log", self.tr("menu.log"), lambda: self.show_page("log"), "log")]
        self.menu = SideMenu(body, self.tr, items, bottom)
        self.menu.pack(side=self.start, fill="y")
        nb.pack(side=self.start, fill="both", expand=True,
                padx=(8, 0) if not self.rtl else (0, 8))
        nb.bind("<<NotebookTabChanged>>", lambda e: self._page_changed())
        nb.select(self.vehicle_tab)
        self._page_changed()

    def show_page(self, key: str):
        """A menu item: auto_scan, units (the tiles), live (the engine's live
        data, on its unit page) or log."""
        if key == "live":
            self.open_live_data()
            return
        if self.open_unit is not None:
            self.close_unit_page(go_back=False)
        page = {"auto_scan": self.vehicle_tab, "units": self.units_tab, "log": self.log_tab}[key]
        self.nb.select(page)
        self._page_changed()

    def _page_changed(self):
        if not hasattr(self, "menu"):
            return
        current = self.nb.select()
        unit_open = current == str(self.units_tab) and self.open_unit is not None
        self._show_page_buttons("auto_scan" if current == str(self.vehicle_tab)
                                else "unit" if unit_open else None)
        # an open unit has its own menu: the main one makes way for it
        if unit_open and self.menu.winfo_manager():
            self.menu.pack_forget()
        elif not unit_open and not self.menu.winfo_manager():
            self.menu.pack(side=self.start, fill="y", before=self.nb)
        if current == str(self.units_tab):
            live = self.open_unit is not None and self.unit_section == LIVE
            self.menu.set_active("live" if live else "units")
        elif current == str(self.log_tab):
            self.menu.set_active("log")
        else:
            self.menu.set_active("auto_scan")
        self._refresh_path()

    # ---------------------------------------------------------------- systems summary
    def _summary(self):
        return build_summary(self.info, self.dtcs, self.obd_error_key, self.module_results,
                             self.brand, self.tr)

    def _show_summary(self):
        if self.screen != "main" or not hasattr(self, "autoscan"):
            return
        summary = self._summary()
        self.autoscan.show(summary, self.scanned)
        self.units_page.show(summary)
        self._set_connected(self.obd is not None)

    @property
    def scanned(self) -> bool:
        """A Fault Scan has run (or read codes) in this session."""
        return not (self.dtcs is None and self.module_results is None
                    and not self.obd_error_key)

    def system_selected(self, key: str | None):
        """A system was clicked in Topology or List (selected, not opened)."""
        self.selected_system = key
        if hasattr(self, "enter_btn"):
            self.enter_btn.configure(state="normal" if key else "disabled")

    def enter_system(self):
        """Enter System (or a double-click, or a click in the List): the
        selected control unit's page, on its Fault codes, from what was
        already read (no new scan). Its Back returns to Auto scan."""
        if self.selected_system:
            self.open_unit_page(self.selected_system, CODES, AUTO_SCAN)

    # ---------------------------------------------------------------- one control unit
    def open_unit_page(self, key: str, section: str = CODES, came_from: str = UNITS):
        """Open one control unit on the Control units page. Nothing is sent
        to the car; live data starts only with its Start button."""
        row = self.units_page.rows.get(key)
        if row is None:
            return
        if key != self.open_unit:
            self.stop_live()
        if row.obd_ecu is not None and row.obd_ecu != self._live_unit():
            self._set_live_ecu(row.obd_ecu)
        self.open_unit, self.unit_from = key, came_from
        self.unit_section = section
        self.units_page.open_unit(key, section, came_from)
        self.nb.select(self.units_tab)
        self._page_changed()
        self._set_connected(self.obd is not None)

    def show_unit_section(self, section: str):
        """ECU information, Fault codes or Live data of the open unit."""
        if self.open_unit is None:
            return
        if section != LIVE:
            self.stop_live()
        self.unit_section = section
        self.units_page.show_section(section)
        self._page_changed()

    def close_unit_page(self, go_back: bool = True):
        """Back (or Esc): to the tiles, or to Auto scan if it was opened there."""
        if self.open_unit is None:
            return
        self.stop_live()
        came_from = self.unit_from
        self.open_unit, self.unit_from, self.unit_section = None, UNITS, CODES
        self.units_page.close_unit()
        if go_back and came_from == AUTO_SCAN:
            self.nb.select(self.vehicle_tab)
        self._page_changed()
        self._set_connected(self.obd is not None)

    def open_live_data(self):
        """The menu's Live data: the engine's unit page, on Live data. The
        engine is the OBD2 unit that gives the most data (ObdClient.engine_ecu)."""
        rows = [r for r in self.units_page.rows.values() if r.obd_ecu is not None]
        engine = self.obd.engine_ecu if self.obd else None
        row = next((r for r in rows if r.obd_ecu == engine), rows[0] if rows else None)
        if row is None:
            self.show_page("units")
            self._set_status(self.tr("unitpage.live_no_unit"))
            return
        self.open_unit_page(row.key, LIVE, UNITS)

    def unit_details(self, row) -> tuple[ModuleResult | None, str | None]:
        """For ECU information: the unit's module scan result (or its brand
        module, not scanned yet) and the name it gave over OBD2 (Mode 09)."""
        result = None
        if row.module_uid is not None:
            result = next((r for r in self._module_results_or_plan()
                           if r.module.uid == row.module_uid), None)
        name = next((n for e, n, _, _ in self.info.get("ecus", []) if e == row.obd_ecu), None)
        return result, name

    def _unit_plan(self):
        """What 'Clear this unit's codes' would clear: Quick Erase's plan for
        the open unit alone (OBD2 Mode 04 and/or the module clear)."""
        row = self.units_page.rows.get(self.open_unit) if self.open_unit else None
        if row is None:
            return None, None
        return row, plan_quick_erase(ScanSummary([row]), self.module_results)

    def clear_unit_codes(self):
        """The battery check, the confirmation (with the airbag warning for the
        airbag module), then the existing clears, then a fresh read."""
        if not self.obd or self.clear_pending or self.quick_running:
            return
        row, plan = self._unit_plan()
        if row is None or plan.empty:
            return
        self.clear_codes(confirm=lambda obd: self._confirm_clear_unit(obd, row, plan))

    def _confirm_clear_unit(self, obd: ObdClient, row, plan):
        tr = self.tr
        module = plan.modules[0].module if plan.modules else None
        choice = dialogs.ask(self.root, tr, tr("unitpage.clear_title", unit=row.name),
                             unit_clear_body(row, module, tr),
                             [("clear", tr("clear.confirm")), ("cancel", tr("dialog.cancel"))],
                             icon="warning", default="cancel", cancel="cancel", width=78)
        if choice != "clear" or self.obd is not obd:
            self._finish_clear(tr("status.clear_cancelled"))
            return
        self._run_erase(obd, plan, tr("unitpage.clear_title", unit=row.name), row.key)

    def read_unit_codes(self):
        """The unit page's Read: this unit's codes again (OBD2 Mode 03/07/0A
        and, for a brand module, the module's read-only requests). Nothing
        is cleared."""
        if not self.obd or self.clear_pending or self.quick_running or self.unit_reading:
            return
        row = self.units_page.rows.get(self.open_unit) if self.open_unit else None
        if row is None:
            return
        obd, bus, brand = self.obd, self.bus, self.brand
        module = (next((m for m in brand.modules if m.uid == row.module_uid), None)
                  if brand is not None and row.module_uid is not None else None)
        self.stop_live()
        self.unit_reading = True
        self._set_connected(True)
        self._set_status(self.tr("unitpage.reading"))

        def work():
            dtcs = obd.read_dtcs() if row.obd_ecu is not None else None
            mil = self._read_mil(obd) if row.obd_ecu is not None else None
            fresh = rescan_module(bus, brand, module) if module is not None else None
            return dtcs, mil, fresh

        def done(got):
            self.unit_reading = False
            dtcs, mil, fresh = got
            if self.obd is not obd:
                return
            if dtcs is not None:
                self.dtcs, self.obd_error_key = dtcs, None
            if mil is not None and self.info is not None:
                self.info.update(mil)
            if fresh is not None:
                old = self.module_results or [ModuleResult(m, NOT_SCANNED) for m in brand.modules]
                self.module_results = [fresh if r.module.uid == fresh.module.uid else r
                                       for r in old]
            self._show_summary()
            fresh_row = self._summary().row(row.key)
            self._set_status(self.tr("unitpage.read_done",
                                     count=(fresh_row.count or 0) if fresh_row else 0))

        def failed(error):
            self.unit_reading = False
            self._set_connected(self.obd is not None)
            log.warning("Reading the unit's codes failed: %s", error)
            self._set_status(self.tr("unitpage.read_failed"))
        self.worker.submit(work, done, failed)

    # ---------------------------------------------------------------- web search
    def _search_parts(self, tab: str) -> dict:
        return self.unit_search

    def _code_selected(self, tab: str, code: str | None):
        parts = self._search_parts(tab)
        parts["code"] = code
        for b in parts["buttons"]:
            b.configure(state="normal" if code else "disabled")

    def _web_search(self, tab: str, site: str):
        code = self._search_parts(tab)["code"]
        if not code:
            return
        # the make comes from the VIN, else from the brand picked on the first
        # screen (none for Generic OBD2)
        vehicle = vehicle_for_search(self.vehicle_vin(), self.choice, self.vehicle_ident())
        lang = self.settings.get("search_lang", "en")
        url = search_url(site, search_query(code, vehicle, lang), lang)
        log.info("Web search for %s on %s", code.split("-")[0], site)
        try:
            webbrowser.open(url)
        except Exception:
            log.exception("Could not open the web browser")
            self._set_status(self.tr("search.browser_failed"))

    def _build_live_panel(self, f):
        """OBD2 live data of one unit (the open unit's page, Live data)."""
        pw = ttk.Panedwindow(f, orient="horizontal")
        pw.pack(fill="both", expand=True)

        side = ttk.Frame(pw)
        ttk.Label(side, text=self.U(self.tr("live.params_title"), 28), font=("Segoe UI", 9),
                  foreground=MUTED, justify="right" if self.rtl else "left").pack(
            anchor=self.anchor)
        # the buttons and the interval are packed first, at the bottom: on a
        # short window the list gets shorter, the buttons stay visible
        interval = ttk.Frame(side)
        interval.pack(side="bottom", fill="x", pady=(4, 0))
        # the label above the box: the side list can be narrow
        ttk.Label(interval, text=self.T("live.interval"), font=("Segoe UI", 9)).pack(
            anchor=self.anchor)
        self.live_interval_var = tk.StringVar(value=self.settings.get("live_interval", "0.2"))
        self.live_interval_box = ttk.Spinbox(interval, from_=0.2, to=5.0, increment=0.1, width=5,
                                             font=FONT, textvariable=self.live_interval_var)
        self.live_interval_box.pack(anchor=self.anchor)
        ttk.Button(side, text=self.T("live.pick_common"), command=self.pick_common_pids).pack(
            side="bottom", anchor=self.anchor, pady=(4, 0))
        # Start and Stop on their own row: the list stays narrow on a small window
        btns = ttk.Frame(side)
        btns.pack(side="bottom", fill="x", pady=(4, 0))
        self.live_start_btn = ttk.Button(btns, text=self.T("live.start"), command=self.start_live,
                                         style="Accent.TButton", width=7)
        self.live_start_btn.pack(side=self.start)
        self.live_stop_btn = ttk.Button(btns, text=self.T("live.stop"), command=self.stop_live, width=7)
        self.live_stop_btn.pack(side=self.start, padx=6)
        self.pid_tree = self._make_tree(side, [("name", "live.col_param", 160, "text", True)],
                                        selectmode="extended")
        self.pid_tree.pack(fill="both", expand=True, pady=4)

        main = ttk.Frame(pw)
        self.live_rate = tk.StringVar(value=self.T("live.rate_idle"))
        ttk.Label(main, textvariable=self.live_rate, font=FONT).pack(anchor=self.anchor)

        vp = ttk.Panedwindow(main, orient="vertical")
        vp.pack(fill="both", expand=True, pady=(4, 0))
        table_frame = ttk.Frame(vp)
        # five rows asked for (it grows with the window), so the graph keeps room
        self.live_tree = self._make_tree(table_frame, [
            ("name", "live.col_param", 190, "text", True),
            ("value", "live.col_value", 80, "num", True),
            ("unit", "live.col_unit", 70, "text", True),
            ("min", "live.col_min", 65, "num", True),
            ("max", "live.col_max", 65, "num", True)], height=5, style="Live.Treeview")
        self.live_tree.tag_configure("odd", background="#f5f7fa")
        self.live_tree.pack(fill="both", expand=True)
        self.live_tree.bind("<Configure>", lambda e: self._fit_live_columns(e.width))
        vp.add(table_frame, weight=3)

        graph_frame = ttk.Frame(vp)
        sel = ttk.Frame(graph_frame)
        sel.pack(fill="x", pady=(6, 2))
        self.graph_combos = []
        # label, box, label, box (mirrored in Arabic); the boxes share the width
        cols = [0, 1, 2, 3] if not self.rtl else [3, 2, 1, 0]
        for i, key in enumerate(("live.graph_line1", "live.graph_line2")):
            ttk.Label(sel, text=self.T(key), font=FONT, foreground=LiveGraph.COLORS[i]).grid(
                row=0, column=cols[2 * i], padx=4)
            cb = ttk.Combobox(sel, state="readonly", width=8, font=FONT,
                              justify="right" if self.rtl else "left")
            cb.grid(row=0, column=cols[2 * i + 1], sticky="ew", padx=(0, 8) if not self.rtl else (8, 0))
            sel.columnconfigure(cols[2 * i + 1], weight=1)
            cb.bind("<<ComboboxSelected>>", lambda ev, idx=i: self._graph_choice(idx))
            self.graph_combos.append(cb)
        self.graph = LiveGraph(graph_frame, self.tr, height=150)
        self.graph.pack(fill="both", expand=True)
        vp.add(graph_frame, weight=2)

        if self.rtl:
            pw.add(main, weight=3)
            pw.add(side, weight=1)
        else:
            pw.add(side, weight=1)
            pw.add(main, weight=3)

    def _build_log_tab(self, nb):
        f = ttk.Frame(nb, padding=8)
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Checkbutton(top, text=self.T("log.show_raw"), variable=self.show_raw).pack(side=self.start)
        ttk.Button(top, text=self.T("log.open_folder"), command=self.open_log_folder).pack(side=self.end)
        # The log itself stays in English: it is technical and meant for debugging.
        self.log_text = ScrolledText(f, height=10, font=("Consolas", 9), state="disabled")
        self.log_text.pack(fill="both", expand=True, pady=(6, 0))
        return f

    # ================================================================== state <-> widgets
    def _restore_state(self):
        """Fill freshly built widgets from the data already read."""
        connected = self.obd is not None
        self._set_connected(connected)
        if self.info:
            self._show_info(self.info)
        else:
            self.batt_var.set(self.T("bar.battery", value="--"))
        if self.obd is not None and (self.iface_label or self.iface_is_sim):
            self.info_vars["interface"].set(self._iface_text())
        self._show_summary()
        self.autoscan.set_progress(self.scan_progress)
        if self.selected_system:
            self.autoscan.select(self.selected_system)
        self._fill_pid_list()
        if self.open_unit:
            key, self.open_unit = self.open_unit, None
            self.open_unit_page(key, self.unit_section, self.unit_from)
        if self.live_pids:
            self._prepare_live_table(self.live_pids)
            self._update_live_table(self.live_values)
        self._refresh_graph_choices()
        if self.log_lines:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", "\n".join(self.log_lines) + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

    def _iface_text(self) -> str:
        return self.T("device.simulator") if self.iface_is_sim else self.U(self.iface_label or "-")

    # ---------------------------------------------------------------- header icons
    def _vci_name(self) -> str | None:
        """The connected interface's name for the VCI icon, None if none."""
        if self.obd is None:
            return None
        return self.tr("device.simulator") if self.iface_is_sim else (self.iface_label or "-")

    def _refresh_header(self):
        if self.screen != "main" or not hasattr(self, "status_icons"):
            return
        icons = self.status_icons
        icons.volts = self.info.get("battery") if self.obd is not None else None
        icons.vci_name = self._vci_name()
        icons.protocol = self.info.get("protocol") if self.obd is not None else None
        icons.online = self.online
        icons.odometer = self.info.get("odometer") if self.obd is not None else None
        icons.refresh()

    def _start_internet_check(self):
        """Once per run, on its own thread (never the car Worker): a light
        connection test every 30 s at most. Results come back through ui_queue."""
        if self.net_checker is not None:
            return
        self.net_checker = InternetChecker(
            lambda online: self.ui_queue.put((self._show_internet, online)),
            check=self.internet_check)
        self.net_checker.start()

    def _show_internet(self, online: bool):
        self.online = online
        if self.screen == "main" and hasattr(self, "status_icons"):
            self.status_icons.set_internet(online)

    def change_language(self, lang: str):
        """Switch the language (the Settings window does this through
        apply_settings)."""
        if lang == self.tr.lang or lang not in LANGUAGES or self.screen == "leaving":
            return
        if self.clear_pending or self.report_busy:
            return
        self.apply_settings({"language": lang})
        self._set_status(self.tr("status.language_changed"))

    # ================================================================== settings
    def _settings_button(self, parent):
        return ttk.Button(parent, text=self.T("settings.open"), command=self.open_settings)

    def px(self, pixels: int) -> int:
        """A size in pixels that follows the text size (table row heights)."""
        return round(pixels * font_factor(self.settings))

    def _apply_font_size(self):
        self.root.tk.call("tk", "scaling", self.base_scaling * font_factor(self.settings))

    def _unit_text(self, pid: int) -> str:
        return unit_name(shown_unit(PIDS[pid].unit, self.settings), self.tr)

    def open_settings(self):
        if self.clear_pending or self.report_busy:
            self._set_status(self.tr("settings.busy"))
            return
        if self.settings_dialog is not None and self.settings_dialog.winfo_exists():
            self.settings_dialog.lift()
            return
        values = dict(self.settings)
        if self.screen == "main":
            values["live_interval"] = self.live_interval_var.get()
        self.settings_dialog = SettingsDialog(
            self.root, self.tr, values, lambda v: self.apply_settings(v, later=True))

    def apply_settings(self, values: dict, later: bool = False) -> str | None:
        """Check, store and apply new settings. Returns an error text for the
        Settings window, or None. With 'later', the window is rebuilt after
        the Settings window has closed (it is one of the window's children)."""
        if self.clear_pending or self.report_busy:
            return self.tr("settings.busy")
        if "live_interval" in values:
            try:
                parse_poll_interval(values["live_interval"], self.tr)
            except ValueError as e:
                return str(e)
        old = dict(self.settings)
        self.settings.update(values)
        if self.screen == "main" and hasattr(self, "live_interval_var"):
            if "live_interval" in values:
                self.live_interval_var.set(values["live_interval"])
            self.settings["live_interval"] = self.live_interval_var.get()
        save_settings(self.settings)
        rebuild = any(old.get(k) != self.settings.get(k) for k in ("language", "font_size"))
        units = any(old.get(k) != self.settings.get(k) for k in UNIT_CHOICES)
        if later:
            self.root.after_idle(lambda: self._settings_changed(rebuild, units))
        else:
            self._settings_changed(rebuild, units)
        return None

    def _settings_changed(self, rebuild: bool, units: bool):
        if self.screen == "leaving" or not (rebuild or units):
            self._set_status(self.tr("settings.saved"))
            return
        was_live = self.live_running
        self.stop_live()
        if units and self.screen == "main":
            # values, minimum and maximum start again in the new units
            self.live_values, self.live_stats, self.live_time = {}, {}, None
            self._prepare_live_table(self.live_pids)
            self.graph.clear_data()
            self._refresh_graph_choices()
        if rebuild:
            self.tr = Translator(self.settings.get("language"))
            self._apply_font_size()
            self._build_ui()
        elif self.screen != "home":
            self.status_icons.refresh()
        self._set_status(self.tr("settings.saved"))
        if was_live and self.screen == "main":
            self.live_rate.set(self.T("live.rate_stopped"))

    # ================================================================== plumbing
    def _poll_ui(self):
        self.ui_poll_after_id = None
        try:
            for _ in range(200):
                if self.closing and not self.root.winfo_exists():
                    return
                fn, arg = self.ui_queue.get_nowait()
                fn(arg)
        except queue.Empty:
            pass
        except tk.TclError:
            if self.closing:
                return
            raise
        if not self.closing:
            self.ui_poll_after_id = self.root.after(50, self._poll_ui)

    def _append_log(self, line: str):
        self.log_lines.append(line)
        if self.screen != "main":          # no log tab on the brand screen
            return
        t = self.log_text
        t.configure(state="normal")
        t.insert("end", line + "\n")
        if int(t.index("end-1c").split(".")[0]) > 3000:
            t.delete("1.0", "1000.0")
        t.see("end")
        t.configure(state="disabled")

    def _error_text(self, e: Exception) -> str:
        return translated_error_message(e, self.tr)

    def _error(self, e: Exception):
        if self.closing:
            return
        lost_codes = (J2534.ERR_DEVICE_NOT_CONNECTED, J2534.ERR_INVALID_DEVICE_ID,
                      J2534.ERR_INVALID_CHANNEL_ID)
        message = self._error_text(e)
        if isinstance(e, ObdCommunicationError) or (
                isinstance(e, J2534Error) and e.code in lost_codes):
            self._set_status(self.tr("status.connection_lost_closing"))
            dialogs.message(self.root, self.tr, self.tr("dialog.connection_lost_title"), message,
                            icon="warning")
            self.disconnect(then=lambda _: self._set_status(
                self.tr("status.connection_lost", detail=message)))
            self._set_session(SessionStatus(FAILED, message, "session.next.connection_lost"))
            return
        self._set_status(self.tr("status.error", detail=message))
        dialogs.message(self.root, self.tr, self.tr("dialog.error_title"), message, icon="error")

    def _set_connected(self, connected: bool):
        if self.screen == "connect":
            self._set_connect_controls(connected)
            return
        if self.screen != "main":
            return
        protocol = self.info.get("protocol") if connected else None
        if (self.status_icons.vci_name, self.status_icons.protocol) != (self._vci_name(), protocol):
            self.status_icons.protocol = protocol
            self.status_icons.set_vci(self._vci_name())
        state = "normal" if connected else "disabled"
        for b in (self.live_start_btn, self.live_stop_btn):
            b.configure(state=state)
        busy = self.clear_pending or self.quick_running
        has_codes = not plan_quick_erase(self._summary(), self.module_results).empty
        self.erase_btn.configure(state="normal" if connected and not busy and has_codes
                                 else "disabled")
        # no report before a Fault Scan: there would be nothing to save
        self.report_btn.configure(state="normal" if self.scanned and not self.report_busy
                                  and not self.quick_running else "disabled")
        self.enter_btn.configure(state="normal" if self.selected_system else "disabled")
        self.quick_btn.configure(state="normal" if connected and not busy and not self.connecting
                                 else "disabled")
        self.stop_btn.configure(state="normal" if self.quick_running else "disabled")
        # one place for Fault Scan and Stop: Stop while a scan runs
        scan_shown = bool(self.quick_btn.winfo_manager())
        if self.quick_running and scan_shown:
            self.stop_btn.pack(side=self.start, padx=3, before=self.quick_btn)
            self.quick_btn.pack_forget()
        elif not self.quick_running and not scan_shown:
            self.quick_btn.pack(side=self.start, padx=3, before=self.stop_btn)
            self.stop_btn.pack_forget()
        row, plan = self._unit_plan()
        busy = busy or self.unit_reading
        self.unit_erase_btn.configure(
            state="normal" if connected and not busy and plan and not plan.empty else "disabled")
        self.unit_read_btn.configure(
            state="normal" if connected and not busy and row is not None else "disabled")

    def _set_connect_controls(self, connected: bool):
        self.connect_btn.configure(text=self.T("bar.disconnect") if connected else self.T("bar.connect"),
                                   state="disabled" if self.connecting or self.closing else "normal")
        combo_state = "disabled" if connected or self.connecting else "readonly"
        self.dev_combo.configure(state=combo_state)
        self.proto_combo.configure(state=combo_state)
        self.refresh_btn.configure(state="disabled" if connected or self.connecting else "normal")
        self.connect_page.refresh()

    def open_log_folder(self):
        os.makedirs(LOG_DIR, exist_ok=True)
        os.startfile(LOG_DIR)

    # ================================================================== connection
    def _fill_device_combo(self):
        labels = []
        for d in self.devices:
            lab = d.label()
            if not d.loadable:
                lab += "  " + self.tr("device.cannot_use")
            labels.append(self.U(lab))
        labels.append(self.T("device.simulator"))
        self.dev_combo.configure(values=labels)
        if self.device_index is None or self.device_index >= len(labels):
            self.device_index = next((i for i, d in enumerate(self.devices) if d.loadable),
                                     len(self.devices))
        self.dev_combo.current(self.device_index)

    def refresh_devices(self):
        self.devices = list_devices()
        self.device_index = None
        self._fill_device_combo()
        self._set_status(j2534_discovery_notice(len(self.devices), self.tr)
                         or self.tr("status.not_connected"))
        for d in self.devices:
            if not d.loadable:
                log.warning("%s: %s", d.name, d.problem)
        log.info("Python is %d-bit. Found %d J2534 device(s).", PYTHON_BITS, len(self.devices))

    def toggle_connect(self):
        if self.obd is not None:
            self.disconnect()
        else:
            self.connect()

    def connect(self):
        if self.closing or self.connecting:
            return
        idx = self.dev_combo.current()
        self.device_index = idx
        proto_idx = self.proto_combo.current()
        option = None if proto_idx <= 0 else PROTOCOLS[proto_idx - 1]
        if idx < len(self.devices):
            dev = self.devices[idx]
            if not dev.loadable:
                dialogs.message(self.root, self.tr, self.tr("dialog.error_title"),
                                self.tr("device.unusable"),
                                icon="error")
                return
            from ..transport.j2534_bus import J2534CanBus

            def make_bus():
                return J2534CanBus(dev.dll_path, dev.name)
            iface, is_sim = dev.label(), False
        else:
            make_bus = SimulatedCanBus
            iface, is_sim = None, True

        self.connecting = True
        self._set_session(SessionStatus(CONNECTING))
        self._set_status(self.tr("status.connecting"))

        def job():
            bus = make_bus()
            obd = ObdClient(bus)
            try:
                opt = obd.connect(option)
                # the VIN is read only when the technician clicks
                # "Read VIN from car" on step 2
                info = self._collect_info(obd, with_vin=False)
            except Exception:
                bus.shutdown()
                raise
            return bus, obd, opt, info

        def ok(res):
            self.connecting = False
            if self.closing:
                bus, _, _, _ = res
                self.worker.submit(bus.shutdown, lambda _: self._finish_close(),
                                   lambda _: self._finish_close())
                return
            self.bus, self.obd, opt, info = res
            self.iface_label, self.iface_is_sim = iface, is_sim
            self.dtcs, self.obd_error_key = None, None
            self.module_results = None
            self.live_values, self.live_pids, self.live_selection = {}, [], None
            self._show_info(info)
            self._set_status(self.tr("status.connected", protocol=opt.label))
            self._set_session(SessionStatus(CONNECTED, opt.label))
            self._set_connected(True)

        def err(e):
            self.connecting = False
            if self.closing:
                self._finish_close()
                return
            self._set_session(SessionStatus(FAILED, self._error_text(e),
                                            "session.next.failed_connect"))
            self._error(e)

        self.worker.submit(job, ok, err)

    @staticmethod
    def _collect_info(obd: ObdClient, with_vin: bool = True) -> dict:
        """What the car tells on connect. Without with_vin there is no "vin"
        key: step 2 then asks the technician to read it."""
        info = {"protocol": obd.protocol.label}
        reads = [("names", obd.read_ecu_names)]
        if with_vin:
            reads.append(("vin", obd.read_vin))
        for key, fn in (*reads, ("supported", obd.read_supported_pids),
                        ("odometer", obd.read_odometer),
                        ("battery", obd.battery_voltage)):
            try:
                info[key] = fn()
            except Exception as e:
                log.warning("Reading %s failed: %s", key, e)
                info[key] = None
        info.update(App._read_mil(obd))
        info["ecus"] = [(e, obd.ecu_names.get(e), obd.ecu_role(e), len(obd.supported.get(e, ())))
                        for e in obd.ecus]
        return info

    def _show_battery(self, volts, known: bool = True):
        """Battery value in the top bar and the Vehicle tab, plus a red note
        when the interface reads 0 V (the OBD port probably has no power)."""
        batt = battery_text(volts, self.tr) if known else "--"
        self.batt_var.set(self.T("bar.battery", value=batt))
        if self.screen == "connect":
            self.batt_note_var.set(self.U(self.tr("battery.no_power_short"))
                                   if known and battery_no_power(volts) else "")
            return
        self.status_icons.set_battery(volts if known else None)
        if battery_no_power(volts):
            note = self.tr("battery.no_power_note")
            self.batt_note_var.set(self.U(self.tr("battery.no_power_short")))
            self.info_vars["battery"].set(self.U(f"{batt} - {note}"))
        else:
            self.batt_note_var.set("")
            self.info_vars["battery"].set(self.U(batt))

    def module_label(self, ecu_id: int) -> str:
        for e, name, role, _ in self.info.get("ecus", []):
            if e == ecu_id:
                return module_label(e, name, role, self.tr)
        return module_label(ecu_id, None, None, self.tr)

    def _show_info(self, info: dict):
        self.info = info
        if self.screen == "connect":
            self._show_battery(info.get("battery"))
            self.connect_page.refresh()
            return
        if self.screen != "main":
            return
        self.info_vars["protocol"].set(info.get("protocol", "-"))
        self._show_battery(info.get("battery"))
        self.status_icons.set_odometer(info.get("odometer"))
        self._footer_texts()
        self._refresh_path()
        self._fill_pid_list()
        self._show_summary()

    def disconnect(self, then=None):
        self.stop_live()
        self.scan_stop.set()
        self.clear_pending = False
        bus, self.bus, self.obd = self.bus, None, None
        self._set_session(SessionStatus(DISCONNECTED))
        self._set_status(self.tr("status.disconnected"))
        self.batt_var.set(self.T("bar.battery", value="--"))
        self.batt_note_var.set("")
        self._refresh_header()
        # step 2: the button says Connect again, the cable and protocol can be changed
        self._set_connected(False)

        def job():
            if bus:
                bus.shutdown()
        self.worker.submit(job, then, lambda e: then and then(None))

    def on_close(self):
        if self.closing:
            return
        self.closing = True
        if self.net_checker is not None:
            self.net_checker.stop()
        if self.screen == "connect":
            self.connect_btn.configure(state="disabled")
        self.stop_live()
        if self.obd is not None or self.bus is not None:
            self.close_timeout_id = self.root.after(5000, self._force_close)
            self.disconnect(then=lambda _: self._finish_close())
        elif self.connecting:
            self.close_timeout_id = self.root.after(5000, self._force_close)
            self._set_status(self.tr("status.closing_after_connect"))
        else:
            self._finish_close()

    def _finish_close(self):
        if self.close_timeout_id is not None:
            try:
                self.root.after_cancel(self.close_timeout_id)
            except tk.TclError:
                pass
            self.close_timeout_id = None
        if self.ui_poll_after_id is not None:
            try:
                self.root.after_cancel(self.ui_poll_after_id)
            except tk.TclError:
                pass
            self.ui_poll_after_id = None
        for after_id in (getattr(self, "fit_footer_id", None),):
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except tk.TclError:
                    pass
        self.fit_footer_id = None
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _force_close(self):
        self.close_timeout_id = None
        self._finish_close()

    # ================================================================== codes
    def read_codes(self):
        if not self.obd:
            return
        self.stop_live()
        self._set_status(self.tr("status.reading_codes"))
        obd = self.obd

        def work():
            dtcs = obd.read_dtcs()
            return dtcs, self._read_mil(obd)
        self.worker.submit(work, self._codes_read, self._error)

    @staticmethod
    def _read_mil(obd: ObdClient) -> dict:
        """The check-engine light (PID 01 of the engine unit), as info keys.
        Read again with the codes, so a clear turns the Auto scan symbol off."""
        try:
            return {"mil": obd.read_pids([0x01]).get(0x01), "mil_ecu": obd.engine_ecu}
        except Exception as e:
            log.warning("Reading the warning light failed: %s", e)
            return {"mil": None, "mil_ecu": None}

    def _codes_read(self, got):
        dtcs, mil = got
        self.dtcs, self.obd_error_key = dtcs, None
        if self.info is not None:
            self.info.update(mil)
        self._show_summary()
        self._set_status(self.tr("status.codes_read", count=len(dtcs)))

    def clear_codes(self, confirm=None):
        """Battery check, then 'confirm(obd)' (default: the OBD2 clear dialog).
        Quick Erase and the unit page's clear use the same battery check with
        their own dialog."""
        if not self.obd or self.clear_pending:
            return
        self.stop_live()
        self.clear_pending = True
        self._set_connected(True)
        self._set_status(self.tr("status.checking_battery"))
        obd = self.obd

        def voltage_read(value):
            if self.closing or self.obd is not obd:
                self.clear_pending = False
                return
            warning = battery_voltage_warning(value, self.tr)
            if warning and not dialogs.ask_yes_no(self.root, self.tr, self.tr("battery.warn_title"),
                                                  warning, icon="warning", default=False):
                self._finish_clear(self.tr("status.clear_cancelled_battery"))
                return
            (confirm or self._confirm_clear_codes)(obd)

        self.worker.submit(obd.battery_voltage, voltage_read, self._clear_failed)

    def _confirm_clear_codes(self, obd: ObdClient):
        choice = dialogs.ask(self.root, self.tr, self.tr("clear.title"), clear_explanation(self.tr),
                             [("clear", self.tr("clear.confirm")), ("cancel", self.tr("dialog.cancel"))],
                             icon="warning", default="cancel", cancel="cancel", width=78)
        if choice != "clear" or self.obd is not obd:
            self._finish_clear(self.tr("status.clear_cancelled"))
            return
        self._set_status(self.tr("status.clearing"))

        def ok(result):
            self._finish_clear()
            if not result:
                dialogs.message(self.root, self.tr, self.tr("clear.result_title"),
                                self.tr("clear.none_confirmed"), icon="warning")
            else:
                lines = [self.tr("clear.result_line", module=self.module_label(e),
                                 result=clear_result_text(r, self.tr))
                         for e, r in result.items()]
                dialogs.message(self.root, self.tr, self.tr("clear.result_title"),
                                [("normal", ln) for ln in lines])
            self.read_codes()
        self.worker.submit(obd.clear_dtcs, ok, self._clear_failed)

    def _clear_failed(self, error: Exception):
        self._finish_clear()
        self._error(error)

    def _finish_clear(self, status: str | None = None):
        self.clear_pending = False
        if self.obd is not None:
            self._set_connected(True)
        if status:
            self._set_status(status)

    # ================================================================== Quick Erase
    def quick_erase(self):
        """Clear the codes of every system that has codes: the battery check,
        one confirmation (with the airbag warning when the airbag module is
        included), then the existing clear requests, then a fresh read."""
        if not self.obd or self.clear_pending or self.quick_running:
            return
        plan = plan_quick_erase(self._summary(), self.module_results)
        if plan.empty:
            dialogs.message(self.root, self.tr, self.tr("erase.title"), self.tr("erase.nothing"))
            return
        self.clear_codes(confirm=lambda obd: self._confirm_quick_erase(obd, plan))

    def _confirm_quick_erase(self, obd: ObdClient, plan):
        tr = self.tr
        choice = dialogs.ask(self.root, tr, tr("erase.title"), quick_erase_body(plan, tr),
                             [("clear", tr("erase.confirm")), ("cancel", tr("dialog.cancel"))],
                             icon="warning", default="cancel", cancel="cancel", width=78)
        if choice != "clear" or self.obd is not obd:
            self._finish_clear(tr("status.clear_cancelled"))
            return
        self._run_erase(obd, plan, tr("erase.title"))

    def _run_erase(self, obd: ObdClient, plan, title: str, unit: str | None = None):
        """After the confirmation: the clears of erase.run_quick_erase (OBD2
        Mode 04 and the module clears), a fresh read, then the result. For
        one unit (its key in 'unit') the result lists only that unit."""
        tr = self.tr
        self._set_status(tr("status.clearing"))
        bus, brand = self.bus, self.brand

        def ok(got):
            result, mil = got
            self._finish_clear()
            if self.obd is not obd:
                return
            if mil is not None and self.info is not None:
                self.info.update(mil)
            if plan.obd:
                if result.dtcs is not None:
                    self.dtcs, self.obd_error_key = result.dtcs, None
                elif result.obd_error_key:
                    self.dtcs, self.obd_error_key = None, result.obd_error_key
            self.module_results = apply_result(self.module_results, result)
            self._show_summary()
            after = self._summary()
            if unit is not None:
                after = ScanSummary([r for r in after.rows if r.key == unit])
            self._set_status(tr("erase.done", codes=after.total()))
            dialogs.message(self.root, tr, title, quick_erase_result_body(
                result, after, tr, self.module_label, lambda o: clear_result_text(o, tr)))
        def work():
            result = run_quick_erase(obd, bus, brand, plan, confirmed=True)
            # Mode 04 turns the warning light off: read it again
            return result, (self._read_mil(obd) if plan.obd else None)
        self.worker.submit(work, ok, self._clear_failed)

    # ================================================================== Quick Scan
    def quick_scan(self):
        """Vehicle info, OBD2 codes (03, 07, 0A) and, for a brand with module
        data, the module scan. Generic OBD2 mode never runs the module scan."""
        if (not self.obd or self.quick_running or self.clear_pending
                or self.connecting or self.closing):
            return
        self.stop_live()
        self.quick_running = True
        self.scan_stop.clear()
        obd, bus, brand, stop = self.obd, self.bus, self.brand, self.scan_stop
        self._set_session(SessionStatus(IDENTIFYING))
        self._set_status(self.tr("status.quick_started"))
        self._set_progress(0.0)

        def progress(step, module, n, total):        # worker thread: no Tk here
            self.ui_queue.put((self._quick_progress, (step, module, n, total)))

        def ok(result):
            self.quick_running = False
            if self.bus is not bus or self.closing:
                return                                # disconnected meanwhile
            self._quick_done(result)

        def err(e):
            self.quick_running = False
            if self.closing or self.bus is not bus:
                return
            self._set_session(SessionStatus(FAILED, self._error_text(e),
                                            "session.next.failed_scan"))
            self._error(e)
            if self.back_after_quick:
                self.back_after_quick = False
                self.go_connect()

        self.worker.submit(lambda: run_quick_scan(obd, bus, brand, self._collect_info, stop,
                                                  progress), ok, err)

    def _quick_progress(self, args):
        step, module, n, total = args
        if not self.quick_running:
            return
        self._set_progress(progress_fraction(step, n, total, scan_steps(self.brand)))
        if step == IDENTIFY:
            self._set_session(SessionStatus(IDENTIFYING))
        elif step == MODULES:
            self._set_session(SessionStatus(SCANNING, self.tr(
                "session.step.module", module=module.name(self.tr.lang), n=n, total=total)))
        else:
            self._set_session(SessionStatus(SCANNING, self.tr("session.step.obd")))

    def _set_progress(self, fraction: float | None):
        self.scan_progress = fraction
        if self.screen == "main" and hasattr(self, "autoscan"):
            self.autoscan.set_progress(fraction)

    def _quick_done(self, result):
        self._set_progress(1.0)
        self.scan_time = datetime.now()
        if result.info is not None:
            self._show_info(result.info)
        if result.dtcs is not None or result.obd_error_key:
            self.dtcs, self.obd_error_key = result.dtcs, result.obd_error_key
        if result.modules is not None:
            self.module_results = result.modules
        self._show_summary()
        outcome = scan_outcome(result)
        summary = self._summary()
        if outcome == FAILED:
            reason = (self.tr(f"errors.{result.obd_error_key}")
                      if result.obd_error_key and self.tr.has(f"errors.{result.obd_error_key}")
                      else self.tr("errors.unexpected"))
            status = SessionStatus(FAILED, reason, "session.next.connection_lost"
                                   if result.connection_lost else "session.next.failed_scan")
        elif outcome == PARTIAL:
            why = ("session.partial.cancelled" if result.cancelled
                   else "session.partial.connection_lost" if result.connection_lost
                   else "session.partial.incomplete")
            status = SessionStatus(PARTIAL, self.tr(why, codes=summary.total()),
                                   "session.next.connection_lost" if result.connection_lost
                                   else None)
        else:
            status = SessionStatus(COMPLETE, self.tr(
                "session.complete_detail", systems=summary.answered,
                faults=summary.with_faults, codes=summary.total()))
        self._set_status(self.tr(f"session.state.{outcome}"))
        if self.back_after_quick:
            self.back_after_quick = False
            self._set_session(status)
            self.go_connect()
            return
        if result.connection_lost:
            # nothing answers any more: release the cable, keep the results
            self.disconnect()
        self._set_session(status)
        self.close_unit_page(go_back=False)
        self.nb.select(self.vehicle_tab)

    def stop_scan(self):
        if self.quick_running:
            self.scan_stop.set()
            self._set_status(self.tr("status.stopping"))

    # ================================================================== modules (UDS / KWP)
    def _module_results_or_plan(self) -> list[ModuleResult]:
        """The scan results, or every known module as 'not scanned' yet."""
        if self.module_results is not None:
            return self.module_results
        return [ModuleResult(m, NOT_SCANNED) for m in (self.brand.modules if self.brand else ())]

    # ================================================================== live data
    LIVE_COLUMNS = (("name", 190), ("value", 80), ("unit", 70), ("min", 65), ("max", 65))

    def _fit_live_columns(self, width: int):
        """Share the table's width among its columns, so on a small window
        every column stays visible (a Treeview does not shrink them itself)."""
        total = sum(w for _, w in self.LIVE_COLUMNS)
        if width <= 40:
            return
        room = width - 4
        for cid, w in self.LIVE_COLUMNS[1:]:
            self.live_tree.column(cid, width=max(40, w * room // total))
        rest = room - sum(int(self.live_tree.column(c, "width")) for c, _ in self.LIVE_COLUMNS[1:])
        self.live_tree.column("name", width=max(80, rest))

    def _live_unit(self) -> int | None:
        """The OBD2 unit live data reads: the open unit's, else the engine."""
        if self.live_ecu is not None:
            return self.live_ecu
        return self.obd.engine_ecu if self.obd else None

    def _set_live_ecu(self, ecu: int):
        """Another unit's live data: a new PID list, an empty table and graph."""
        self.stop_live()
        self.live_ecu = ecu
        self.live_pids, self.live_selection, self.live_values = [], None, {}
        self.live_stats, self.live_time, self.graph_keys = {}, None, [None, None]
        if self.screen == "main" and hasattr(self, "pid_tree"):
            self._fill_pid_list()
            self._prepare_live_table([])
            self._refresh_graph_choices()
            self.graph.clear_data()
            self.live_rate.set(self.T("live.rate_idle"))

    def _supported_live_pids(self) -> list[int]:
        if not self.obd:
            return []
        return live_pids_for(self.obd.supported, self._live_unit())

    def _fill_pid_list(self):
        self.pid_tree.delete(*self.pid_tree.get_children())
        for pid in self._supported_live_pids():
            self.pid_tree.insert("", "end", iid=str(pid), values=self._row(pid_name(pid, self.tr)))
        if self.live_selection is not None:
            items = [str(p) for p in self.live_selection if self.pid_tree.exists(str(p))]
            self.pid_tree.selection_set(items)
        else:
            self.pick_common_pids()

    def pick_common_pids(self):
        items = [str(p) for p in COMMON_PIDS if self.pid_tree.exists(str(p))]
        self.pid_tree.selection_set(items)

    def _prepare_live_table(self, pids):
        self.live_tree.delete(*self.live_tree.get_children())
        for i, pid in enumerate(pids):
            self.live_tree.insert("", "end", iid=str(pid), tags=("odd",) if i % 2 else (),
                                  values=self._row(pid_name(pid, self.tr), "...",
                                                   self._unit_text(pid), "", ""))

    def _refresh_graph_choices(self):
        numeric = [p for p in self.live_pids if p in PIDS]
        names = [self.tr("live.graph_none")] + [pid_name(p, self.tr) for p in numeric]
        for idx, cb in enumerate(self.graph_combos):
            cb.configure(values=[self.U(n) for n in names])
            key = self.graph_keys[idx]
            cb.current(numeric.index(key) + 1 if key in numeric else 0)
            self._apply_graph_series(idx, key if key in numeric else None, reset=False)
        self._graph_pid_order = numeric

    def _graph_choice(self, idx: int):
        pos = self.graph_combos[idx].current()
        key = self._graph_pid_order[pos - 1] if pos > 0 else None
        self.graph_keys[idx] = key
        self._apply_graph_series(idx, key)

    def _apply_graph_series(self, idx: int, key, reset: bool = True):
        if key is None:
            self.graph.set_series(idx, None)
            return
        self.graph.set_series(idx, key, pid_name(key, self.tr), self._unit_text(key))

    def start_live(self):
        if self.live_running or not self.obd:
            return
        pids = [int(i) for i in self.pid_tree.selection()]
        if not pids:
            dialogs.message(self.root, self.tr, self.tr("dialog.live_title"),
                            self.tr("live.pick_one"))
            return
        try:
            interval = parse_poll_interval(self.live_interval_var.get(), self.tr)
        except ValueError as e:
            dialogs.message(self.root, self.tr, self.tr("dialog.live_title"), str(e), icon="error")
            return
        self.settings["live_interval"] = self.live_interval_var.get()
        save_settings(self.settings)
        pids.sort(key=lambda p: COMMON_PIDS.index(p) if p in COMMON_PIDS else 100 + p)
        self.live_selection = list(pids)
        self.live_pids = pids
        self.live_values = {}
        self.live_stats = {}
        self._prepare_live_table(pids)
        # default graph lines: RPM and coolant temperature if picked
        defaults = [p for p in GRAPH_DEFAULTS if p in pids] or pids[:1]
        for idx in range(2):
            if self.graph_keys[idx] not in pids:
                self.graph_keys[idx] = defaults[idx] if idx < len(defaults) else None
        self._refresh_graph_choices()
        self.graph.clear_data()

        self.live_stop.clear()
        self.live_running = True
        obd, stop, ui, ecu = self.obd, self.live_stop, self.ui_queue, self._live_unit()
        self._set_status(self.tr("status.live_running"))

        def loop():
            starts = []
            missed_cycles = 0
            empty_since = None
            while not stop.is_set():
                cycle_start = time.monotonic()
                vals = obd.read_pids(pids, ecu=ecu, cancel_event=stop)
                if stop.is_set():
                    break
                if vals:
                    missed_cycles = 0
                    empty_since = None
                else:
                    missed_cycles += 1
                    if empty_since is None:
                        empty_since = cycle_start
                starts.append(cycle_start)
                starts = [stamp for stamp in starts if cycle_start - stamp <= 5.0]
                elapsed = starts[-1] - starts[0] if len(starts) > 1 else 0.0
                rate = (len(starts) - 1) / elapsed if elapsed > 0 else 0.0
                ui.put((self._update_live, (vals, rate, time.monotonic())))
                empty_seconds = time.monotonic() - empty_since if empty_since is not None else 0.0
                if live_data_loss_check_due(missed_cycles, empty_seconds):
                    if obd.connection_check(timeout=0.3):
                        missed_cycles = 0
                        empty_since = None
                    else:
                        raise ObdCommunicationError(
                            "The vehicle stopped responding to live-data requests.",
                            key="live_no_response")
                remaining = interval - (time.monotonic() - cycle_start)
                if stop.wait(max(0.0, remaining)):
                    break
            return None

        def done(_):
            self.live_running = False
            if not self.closing:
                self.live_rate.set(self.T("live.rate_stopped"))

        def err(e):
            self.live_running = False
            self.live_rate.set(self.T("live.rate_stopped"))
            self._error(e)
        self.worker.submit(loop, done, err)

    def stop_live(self):
        self.live_stop.set()

    def _update_live(self, arg):
        vals, rate, stamp = arg
        if self.live_stop.is_set():
            return
        self.live_rate.set(self.T("live.rate", rate=f"{rate:.1f}"))
        vals = {pid: convert_value(v, PIDS[pid].unit, self.settings) if pid in PIDS else v
                for pid, v in vals.items()}
        self.live_values.update(vals)
        self.live_time = datetime.now()
        for pid, v in vals.items():
            if is_number(v):
                st = self.live_stats.setdefault(pid, [v, v])
                st[0], st[1] = min(st[0], v), max(st[1], v)
        self._update_live_table(vals)
        self.graph.add(stamp, vals)

    def _update_live_table(self, vals):
        for pid, v in vals.items():
            if not self.live_tree.exists(str(pid)):
                continue
            mn = mx = ""
            if pid in self.live_stats:
                mn, mx = (format_value(x) for x in self.live_stats[pid])
            self.live_tree.item(str(pid), values=self._row(
                pid_name(pid, self.tr), format_value(v), self._unit_text(pid), mn, mx))

    # ================================================================== report
    def save_report(self):
        """Report details form -> VIN question -> file name -> PDF. The report
        is built from the same scan summary as the Vehicle tab."""
        if self.report_busy:
            return
        if not self.scanned or self.quick_running:
            dialogs.message(self.root, self.tr, self.tr("report.save_title"),
                            self.tr("report.scan_first"))
            return
        details = ask_details(self.root, self.tr, self.report_details,
                              self.info.get("odometer"))
        if details is None:
            return
        self.report_details = details
        include_vin = False
        if self.vehicle_vin():
            choice = dialogs.ask(self.root, self.tr, self.tr("report.ask_vin_title"),
                                 self.tr("report.ask_vin_text"),
                                 [("include", self.tr("report.include_vin")),
                                  ("exclude", self.tr("report.exclude_vin")),
                                  ("cancel", self.tr("dialog.cancel"))],
                                 icon="question", default="exclude", cancel="cancel")
            if choice == "cancel":
                return
            include_vin = choice == "include"
        folder = self.settings.get("report_dir") or str(Path.home() / "Documents")
        path = filedialog.asksaveasfilename(
            parent=self.root, title=self.tr("report.save_title"), defaultextension=".pdf",
            initialdir=folder if os.path.isdir(folder) else str(Path.home()),
            initialfile=default_filename(),
            filetypes=[(self.tr("report.file_type"), "*.pdf")])
        if not path:
            return
        self.settings["report_dir"] = os.path.dirname(path)
        save_settings(self.settings)
        self.report_busy = True
        self._set_status(self.tr("status.saving_report"))
        self._write_report(path, include_vin)

    def _snapshot(self) -> SessionSnapshot:
        return SessionSnapshot(
            brand_name=self.choice.name(self.tr.lang) if self.choice else None,
            vin=self.vehicle_vin(), ident=self.vehicle_ident(),
            odometer=self.info.get("odometer"),
            details=self.report_details,
            interface=self.tr("device.simulator") if self.iface_is_sim else self.iface_label,
            protocol=self.info.get("protocol"), summary=self._summary(),
            dtcs=self.dtcs, modules=self.module_results, test_time=self.scan_time)

    def _write_report(self, path: str, include_vin: bool):
        try:
            report = build_report(self._snapshot(), self.tr, include_vin)
            write_pdf(report, path)
        except (ReportError, OSError) as e:
            log.exception("Failed to save PDF report")
            self.report_busy = False
            message = report_error_message(e, self.tr)
            self._set_status(message)
            dialogs.message(self.root, self.tr, self.tr("report.save_title"),
                            message, icon="error")
            return
        self.report_busy = False
        self._set_status(self.tr("status.report_saved", path=path))
        if dialogs.ask_yes_no(self.root, self.tr, self.tr("report.saved_title"),
                              self.tr("report.saved_text", path=path), icon="info", default=True):
            try:
                os.startfile(path)
            except OSError as e:
                log.warning("Could not open report: %s", e)


def main():
    path = setup_logging()
    try:  # sharp text on high-resolution screens
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except tk.TclError:
        pass
    App(root)
    log.info("Session log file: %s", path)
    root.mainloop()


if __name__ == "__main__":
    main()
