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
from ..diag import (MODULE_KINDS, NOT_SCANNED, BrandDataError, ModuleResult, clear_module,
                    load_brand)
from ..diag import scan_modules as run_module_scan
from ..diag.scan import scan_module
from ..j2534 import PYTHON_BITS, J2534Error, list_devices
from ..j2534 import constants as J2534
from ..obd import PIDS, PROTOCOLS, ObdClient, ObdCommunicationError, ObdError
from ..presentation import (MODULE_HELP, battery_no_power, battery_text, clear_explanation,
                            codes_summary, format_value, group_dtcs, is_number, mil_text,
                            module_clear_body, module_clear_result_body,
                            module_display_label, module_dtcs, module_label, module_row,
                            module_status_text, module_summary, pid_name,
                            quick_erase_body, quick_erase_result_body, unit_name)
from ..quickscan import (BUSY_STATES, COMPLETE, CONNECTED, CONNECTING, DISCONNECTED, FAILED,
                         IDENTIFY, IDENTIFYING, MODULES, PARTIAL, SCANNING,
                         SessionStatus, build_summary,
                         progress_fraction, run_quick_scan, scan_outcome, scan_steps,
                         status_texts)
from ..report import ReportError, SessionSnapshot, build_report, default_filename, write_pdf
from ..netcheck import InternetChecker, is_online
from ..report.details import ReportDetails
from ..settings import load_settings, save_settings
from ..sim import SimulatedCanBus
from ..vin import year_from_vin
from ..websearch import GOOGLE, YOUTUBE, search_query, search_url, vehicle_for_search
from . import dialogs
from .autoscan_page import AutoScanPage
from .home import BG as HOME_BG
from .home import BrandHome
from .connect_page import ConnectPage
from .side_menu import SideMenu
from .status_icons import StatusIcons
from .report_form import ask_details
from .validation import (battery_voltage_warning, clear_result_text,
                         j2534_discovery_notice, live_data_loss_check_due,
                         parse_poll_interval, report_error_message,
                         translated_error_message)
from .widgets import MUTED, CodesView, LiveGraph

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
        self.scan_running = False
        self.scan_stop = threading.Event()
        self.selected_module_uid: int | None = None

        # Quick Scan and the session status bar
        self.session = SessionStatus(DISCONNECTED)
        self.quick_running = False
        self.back_after_quick = False
        self.obd_error_key: str | None = None    # why the last OBD2 code read failed
        self.selected_system: str | None = None  # Auto scan selection (SystemRow.key)
        self.open_unit: str | None = None        # the unit whose codes are open, if any
        self.scan_progress: float | None = None  # Quick Scan progress, 0..1

        # The brand screen comes first. choice is the picked brand (None for
        # Generic OBD2); brand holds its module data, only for a ready brand.
        # Screens: "home" (1 Brand), "connect" (2 Connect and identify) and
        # "main" (3 Diagnose). manual_vin is a VIN typed on step 2.
        self.screen = "home"
        self.choice = None
        self.brand = None
        self.connect_page: ConnectPage | None = None
        self.manual_vin: str | None = None
        self.vin_reading = False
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
            tree.column(cid, width=width, anchor=anchor, stretch=stretch)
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
        style.configure("Treeview", font=FONT, rowheight=24)
        style.configure("Treeview.Heading", font=FONT_BOLD)
        style.configure("Live.Treeview", font=("Segoe UI", 11), rowheight=28)
        style.configure("Accent.TButton", font=FONT_BOLD)

        self.show_raw = tk.BooleanVar(value=self.show_raw_flag)
        self.show_raw.trace_add("write", lambda *_: setattr(
            self, "show_raw_flag", bool(self.show_raw.get())))
        self.status_var = tk.StringVar(value=self.U(self.status_text))
        self.batt_var = tk.StringVar()
        self.search_arabic = tk.BooleanVar(value=self.settings.get("search_lang") == "ar")
        self.search_arabic.trace_add("write", lambda *_: self._save_search_lang())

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
        ttk.Label(self.root, textvariable=self.status_var, relief="sunken", anchor=self.anchor,
                  padding=(8, 3), font=FONT).pack(side="bottom", fill="x")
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
        """State of the session, what is happening, and what to do next."""
        bar = tk.Frame(self.root, bg="#f8fafc", highlightthickness=1,
                       highlightbackground="#d9dee7")
        bar.pack(side="top", fill="x", padx=8, pady=(4, 0))
        s, e = self.start, self.end
        self.session_chip = tk.Label(bar, font=FONT_BOLD, padx=10, pady=3)
        self.session_chip.pack(side=s, padx=8, pady=6)
        texts = tk.Frame(bar, bg="#f8fafc")
        texts.pack(side=s, fill="x", expand=True)
        self.session_msg = tk.StringVar()
        self.session_next = tk.StringVar()
        tk.Label(texts, textvariable=self.session_msg, font=FONT_BOLD, bg="#f8fafc",
                 anchor=self.anchor, justify="right" if self.rtl else "left").pack(fill="x")
        tk.Label(texts, textvariable=self.session_next, font=FONT, bg="#f8fafc", fg=MUTED,
                 anchor=self.anchor, justify="right" if self.rtl else "left").pack(fill="x")

    def _set_session(self, status: SessionStatus):
        self.session = status
        if self.screen != "main" or not hasattr(self, "session_chip"):
            return
        message, nxt = status_texts(status, self.tr)
        bg, fg = self.SESSION_COLORS[status.state]
        self.session_chip.configure(text=self.T(f"session.chip.{status.state}"), bg=bg, fg=fg)
        self.session_msg.set(self.U(message, 120))
        self.session_next.set(self.U(self.tr("session.next_label", action=nxt), 140))
        self._set_connected(self.obd is not None)

    # ---------------------------------------------------------------- brand screen
    def _build_home(self):
        """First screen: pick the car brand (or Generic OBD2)."""
        page = tk.Frame(self.root, bg=HOME_BG)
        page.pack(fill="both", expand=True)
        head = tk.Frame(page, bg=HOME_BG)
        head.pack(fill="x", padx=24, pady=(18, 4))
        s, e = self.start, self.end
        langs = list(LANGUAGES)
        self.lang_combo = ttk.Combobox(head, state="readonly", width=9, font=FONT,
                                       values=[LANGUAGES[k] for k in langs])
        self.lang_combo.current(langs.index(self.tr.lang))
        self.lang_combo.bind("<<ComboboxSelected>>", lambda ev: self.change_language(
            langs[self.lang_combo.current()]))
        self.lang_combo.pack(side=e, anchor="n")
        tk.Label(head, text=self.T("lang.label"), font=FONT, bg=HOME_BG).pack(
            side=e, anchor="n", padx=4)
        titles = tk.Frame(head, bg=HOME_BG)
        titles.pack(side=s, fill="x", expand=True)
        tk.Label(titles, text=self.T("home.title"), font=("Segoe UI Semibold", 20),
                 bg=HOME_BG, fg="#111827").pack(anchor=self.anchor)
        tk.Label(titles, text=self.T("home.subtitle"), font=("Segoe UI", 10),
                 bg=HOME_BG, fg=MUTED).pack(anchor=self.anchor)
        self.home = BrandHome(page, self.tr, self.brand_entries, self.choose_brand)
        self.home.pack(fill="both", expand=True)

    def _brand_label(self) -> str:
        return self.choice.name(self.tr.lang) if self.choice else self.tr("home.generic")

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
        """Bottom of step 3, one row: the car (VIN, brand and year, warning
        light) on the start side, the buttons on the end side. Report, Quick
        Erase, Fault Scan, Stop and Enter System belong to the Auto scan page
        and are shown only there; Back (Esc) is on every page."""
        bg = self.FOOTER_BG
        bar = tk.Frame(self.root, bg=bg, highlightthickness=1, highlightbackground="#d9dee7")
        bar.pack(side="bottom", fill="x", padx=8, pady=(2, 4))
        s, e = self.start, self.end
        style = ttk.Style()
        style.configure("Footer.TButton", font=("Segoe UI", 10), padding=(8, 7))
        # the buttons are packed first: on a narrow window the car info is cut, not them
        buttons = tk.Frame(bar, bg=bg)
        buttons.pack(side=e, padx=(4, 6) if not self.rtl else (6, 4), pady=5)
        self.page_buttons = tk.Frame(buttons, bg=bg)
        self.info_vars = {k: tk.StringVar(value="-") for k in
                          ("vin", "brand", "year", "protocol", "battery", "mil", "interface")}
        info = self.footer_info = tk.Frame(bar, bg=bg)
        self.footer_bar, self.footer_buttons = bar, buttons
        info.pack(side=s, fill="x", expand=True, padx=(10, 4) if not self.rtl else (4, 10))
        tk.Label(info, textvariable=self.info_vars["vin"], font=("Consolas", 12, "bold"),
                 bg=bg).pack(side=s)
        tk.Label(info, textvariable=self.info_vars["brand"], font=FONT_BOLD,
                 bg=bg).pack(side=s, padx=12)
        # last, so it is the first thing cut on a narrow window
        self.mil_label = tk.Label(info, textvariable=self.info_vars["mil"], font=("Segoe UI", 9),
                                  fg=MUTED, bg=bg)
        self.mil_label.pack(side=s)
        self.info_vars["brand"].set(self.U(self._brand_label()))
        self.info_vars["mil"].set("")
        specs = [("report_btn", "action.report", self.save_report),
                 ("erase_btn", "action.quick_erase", self.quick_erase),
                 ("quick_btn", "action.fault_scan", self.quick_scan),
                 ("stop_btn", "session.stop", self.stop_scan),
                 ("enter_btn", "action.enter", self.enter_system)]
        for name, key, command in specs:
            b = ttk.Button(self.page_buttons, text=self.T(key), command=command, width=12,
                           style="Footer.TButton")
            b.pack(side=s, padx=3)
            setattr(self, name, b)
        self.esc_btn = ttk.Button(buttons, text=self.T("action.esc"), command=self.go_connect,
                                  width=12, style="Footer.TButton")
        self.esc_btn.pack(side=s, padx=3)
        self.back_btn = self.esc_btn
        self._show_page_buttons(True)
        self.footer_wrapped = False
        bar.bind("<Configure>", lambda e: self._fit_footer())

    def _fit_footer(self):
        """Keep the VIN and the car in one piece: on a narrow window the
        warning light goes first (never shown half); if the VIN and car still
        do not fit next to the buttons, they move to their own line above them."""
        if not hasattr(self, "footer_bar") or not self.footer_bar.winfo_exists():
            return
        width = self.footer_bar.winfo_width()
        if width <= 1:
            return
        info, s = self.footer_info, self.start
        car = sum(w.winfo_reqwidth() + 12 for w in info.winfo_children()
                  if w is not self.mil_label)
        # measured from the buttons shown now (the frame's own size updates later)
        shown = [self.esc_btn] + ([self.page_buttons] if self.page_buttons.winfo_manager() else [])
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
        space = (width - 40 if wrap else room) - car
        show_mil = self.mil_label.winfo_reqwidth() <= space
        if show_mil and not self.mil_label.winfo_manager():
            self.mil_label.pack(side=s)
        elif not show_mil and self.mil_label.winfo_manager():
            self.mil_label.pack_forget()

    def _show_page_buttons(self, show: bool):
        """The Auto scan buttons, before Back (Esc); Back alone on other pages."""
        if show and not self.page_buttons.winfo_manager():
            self.page_buttons.pack(side=self.start, before=self.esc_btn)
        elif not show and self.page_buttons.winfo_manager():
            self.page_buttons.pack_forget()
        self.root.after_idle(self._fit_footer)      # after the buttons are measured again

    def _vehicle_line(self) -> str:
        """'Toyota 2002': the brand picked on step 1 and the year from the VIN."""
        year = year_from_vin(self.vehicle_vin())
        brand = self._brand_label()
        return self.tr("autoscan.vehicle", brand=brand, year=year) if year else brand

    def choose_brand(self, entry):
        """A tile was picked. A ready brand opens the full app with its module
        data; any other brand (or Generic OBD2) opens in generic OBD2 mode."""
        if self.screen != "home":
            return
        self.choice, self.brand = entry, None
        if entry is not None and entry.ready:
            try:
                self.brand = load_brand(entry.brand_file)
            except BrandDataError as e:
                log.error("Brand data could not be loaded: %s", e)
        log.info("Brand chosen: %s (%s)", entry.key if entry else "generic",
                 "full" if self.brand else "generic OBD2")
        self.screen = "connect"
        self._build_ui()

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
        self.module_results, self.selected_module_uid = None, None
        self.live_pids, self.live_selection, self.live_values = [], None, {}
        self.live_stats, self.live_time, self.graph_keys = {}, None, [None, None]
        self.choice, self.brand, self.manual_vin = None, None, None
        self.selected_system, self.scan_progress, self.open_unit = None, None, None
        self.report_details, self.scan_time = ReportDetails(), None
        self.screen = "home"
        self._build_ui()

    def go_connect(self):
        """Step 3 -> step 2 (button or Esc). The connection stays open.
        With a control unit's codes open, Esc first goes back to the list."""
        if self.screen != "main" or self.closing:
            return
        if self.open_unit is not None and hasattr(self, "autoscan"):
            self.autoscan.close_unit()
            return
        if self.quick_running:
            # stop the Quick Scan first; step 2 opens when it has ended
            self.back_after_quick = True
            self.stop_scan()
            return
        if self.connecting or self.clear_pending or self.report_busy or self.scan_running:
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
        """'Read VIN from car' on step 2 (the VIN is also read on connect)."""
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

    def continue_to_main(self, skip_vin: bool = False):
        """Step 2 -> step 3. Needs a connection and a VIN that is not of
        another brand; skip_vin is "Continue without VIN" after its warning."""
        if self.screen != "connect" or not self.connect_page:
            return
        view = self.connect_page.refresh()
        if self.connecting or self.vin_reading:
            return
        if not (view.can_continue or (skip_vin and view.offer_skip)):
            return
        log.info("Step 3 opened (%s)", "without VIN" if skip_vin else f"VIN check: {view.check}")
        self.screen = "main"
        self._build_ui()
        self._set_status(self.tr("status.connected", protocol=self.info.get("protocol", "-")))
        self.quick_scan()

    def continue_without_vin(self):
        if not self.connect_page or not self.connect_page.refresh().offer_skip:
            return
        if dialogs.ask_yes_no(self.root, self.tr, self.tr("connect.skip_title"),
                              self.tr("connect.skip_text", brand=self._brand_label()),
                              icon="warning", default=False):
            self.continue_to_main(skip_vin=True)

    def vehicle_vin(self) -> str | None:
        """The VIN in use: read from the car, else the one typed on step 2."""
        return self.info.get("vin") or self.manual_vin

    def _build_connection_bar(self):
        # One row: the battery, VCI and internet icons, and the language. The
        # cable, protocol and the Connect button are on step 2.
        row2 = ttk.Frame(self.root, padding=(8, 8, 8, 4))
        row2.pack(side="top", fill="x")
        s, e = self.start, self.end

        self.status_icons = StatusIcons(row2, self.tr)
        self.status_icons.pack(side=s)
        self._refresh_header()
        self._start_internet_check()
        langs = list(LANGUAGES)
        self.lang_combo = ttk.Combobox(row2, state="readonly", width=9, font=FONT,
                                       values=[LANGUAGES[k] for k in langs])
        self.lang_combo.current(langs.index(self.tr.lang))
        self.lang_combo.bind("<<ComboboxSelected>>", lambda ev: self.change_language(
            langs[self.lang_combo.current()]))
        self.lang_combo.pack(side=e)
        ttk.Label(row2, text=self.T("lang.label"), font=FONT).pack(side=e, padx=4)
        # packed last: on a narrow window this note is cut short, not the controls
        self.batt_note_var = tk.StringVar()
        ttk.Label(row2, textvariable=self.batt_note_var, font=FONT_BOLD,
                  foreground=WARNING_RED).pack(side=s, padx=10)

    PAGE_OF_MENU = {"auto_scan": "vehicle_tab", "live": "live_tab", "log": "log_tab"}

    def _build_body(self):
        """Side menu (start side) and the page it shows. The pages sit in a
        notebook whose tabs are hidden: the menu picks the page."""
        body = ttk.Frame(self.root)
        body.pack(fill="both", expand=True, padx=8, pady=4)
        style = ttk.Style()
        style.layout("Pages.TNotebook.Tab", [])
        style.configure("Pages.TNotebook", borderwidth=0, tabmargins=0)
        nb = ttk.Notebook(body, style="Pages.TNotebook")
        self.nb = nb
        self.autoscan = AutoScanPage(nb, self)
        self.vehicle_tab = self.autoscan
        self.systems_tree = self.autoscan.tree
        self.codes_tab = self._build_codes_tab(nb)
        self.modules_tab = self._build_modules_tab(nb)
        self.live_tab = self._build_live_tab(nb)
        self.log_tab = self._build_log_tab(nb)
        pages = [(self.vehicle_tab, "tab.vehicle"), (self.codes_tab, "tab.codes"),
                 (self.modules_tab, "tab.modules"), (self.live_tab, "tab.live"),
                 (self.log_tab, "tab.log")]
        if self.brand is None:
            # generic OBD2 mode: engine codes and live data only. The modules
            # page is still built (other code refers to it) but not shown.
            pages.pop(2)
        for frame, key in pages:
            nb.add(frame, text=self.T(key))
        items = [("auto_scan", self.tr("menu.auto_scan"),
                  lambda: self.show_page("auto_scan"), "auto_scan"),
                 ("units", self.tr("menu.units"), lambda: self.show_page("units"), "units"),
                 ("live", self.tr("menu.live"), lambda: self.show_page("live"), "live"),
                 ("report", self.tr("menu.report"), lambda: self.save_report(), "report")]
        bottom = [("log", self.tr("menu.log"), lambda: self.show_page("log"), "log")]
        self.menu = SideMenu(body, self.tr, items, bottom)
        self.menu.pack(side=self.start, fill="y")
        nb.pack(side=self.start, fill="both", expand=True,
                padx=(8, 0) if not self.rtl else (0, 8))
        nb.bind("<<NotebookTabChanged>>", lambda e: self._page_changed())
        nb.select(self.vehicle_tab)
        self._page_changed()

    def show_page(self, key: str):
        """A menu item: auto_scan, units (the brand's modules, or the OBD2
        codes in generic mode), live or log."""
        if key == "units":
            page = self.modules_tab if self.brand is not None else self.codes_tab
        else:
            page = getattr(self, self.PAGE_OF_MENU[key])
        if key == "auto_scan":
            self.autoscan.close_unit()
        self.nb.select(page)
        self._page_changed()

    def _page_changed(self):
        if not hasattr(self, "menu"):
            return
        current = self.nb.select()
        self._show_page_buttons(current == str(self.vehicle_tab))
        for key, attr in (("auto_scan", "vehicle_tab"), ("units", "codes_tab"),
                          ("units", "modules_tab"), ("live", "live_tab"), ("log", "log_tab")):
            if current == str(getattr(self, attr)):
                self.menu.set_active(key)
                return

    # ---------------------------------------------------------------- systems summary
    def _summary(self):
        return build_summary(self.info, self.dtcs, self.obd_error_key, self.module_results,
                             self.brand, self.tr)

    def _show_summary(self):
        if self.screen != "main" or not hasattr(self, "autoscan"):
            return
        summary = self._summary()
        scanned = not (self.dtcs is None and self.module_results is None
                       and not self.obd_error_key)
        self.autoscan.show(summary, scanned)
        self._set_connected(self.obd is not None)

    def system_selected(self, key: str | None):
        """A system was clicked in Topology or List (selected, not opened)."""
        self.selected_system = key
        if hasattr(self, "enter_btn"):
            self.enter_btn.configure(state="normal" if key else "disabled")

    def enter_system(self):
        """Enter System (or a double-click, or a click in the List): the
        selected control unit's codes, from what was already read (no new scan)."""
        if self.selected_system:
            self.nb.select(self.vehicle_tab)
            self.autoscan.open_unit(self.selected_system)
            self._page_changed()

    def unit_opened(self, key: str | None):
        """The Auto scan page opened (key) or closed (None) a unit's codes."""
        self.open_unit = key

    def _build_codes_tab(self, nb):
        f = ttk.Frame(nb, padding=8)
        top = ttk.Frame(f)
        top.pack(fill="x")
        self.read_codes_btn = ttk.Button(top, text=self.T("codes.read"), command=self.read_codes,
                                         style="Accent.TButton", width=16)
        self.read_codes_btn.pack(side=self.start)
        self.clear_codes_btn = ttk.Button(top, text=self.T("codes.clear"), command=self.clear_codes,
                                          width=16)
        self.clear_codes_btn.pack(side=self.start, padx=6)
        self.codes_summary = tk.StringVar(value="")
        ttk.Label(top, textvariable=self.codes_summary, font=FONT_BOLD).pack(side=self.start, padx=12)
        self.codes_search = self._build_search_bar(f, "codes")
        self.codes_search["bar"].pack(fill="x", pady=(8, 0))
        self.codes_view = CodesView(f, self.tr,
                                    on_select=lambda c: self._code_selected("codes", c))
        self.codes_view.pack(fill="both", expand=True, pady=(6, 0))
        return f

    def _build_modules_tab(self, nb):
        f = ttk.Frame(nb, padding=8)
        top = ttk.Frame(f)
        top.pack(fill="x")
        self.scan_btn = ttk.Button(top, text=self.T("modules.scan"), command=self.scan_modules,
                                   style="Accent.TButton", width=16)
        self.scan_btn.pack(side=self.start)
        # the bottom Stop is only on the Auto scan page: this one stops the module scan here
        self.module_stop_btn = ttk.Button(top, text=self.T("session.stop"), command=self.stop_scan,
                                          width=9)
        self.module_stop_btn.pack(side=self.start, padx=(6, 0) if not self.rtl else (0, 6))
        self.module_clear_btn = ttk.Button(top, text=self.T("modules.clear"),
                                           command=self.clear_module_codes)
        self.module_clear_btn.pack(side=self.start, padx=6)
        self.modules_summary = tk.StringVar(value="")
        brand_name = self.brand.name(self.tr.lang) if self.brand else "-"
        ttk.Label(top, text=self.T("modules.brand", brand=brand_name), font=FONT,
                  foreground=MUTED).pack(side=self.end)
        for key in ("modules.intro", "modules.legend"):
            ttk.Label(f, text=self.U(self.tr(key), 105), font=("Segoe UI", 9), foreground=MUTED,
                      justify="right" if self.rtl else "left").pack(anchor=self.anchor, pady=(4, 0))

        # module list on top, the selected module's details and codes below
        # (full width, so long descriptions are not cut off)
        pw = ttk.Panedwindow(f, orient="vertical")
        pw.pack(fill="both", expand=True, pady=(6, 0))
        left = ttk.Frame(pw)
        self.module_tree = self._make_tree(left, [
            ("name", "modules.col_name", 250, "text", True),
            ("address", "modules.col_address", 120, "text", False),
            ("protocol", "modules.col_protocol", 110, "text", False),
            ("status", "modules.col_status", 110, "text", True),
            ("codes", "modules.col_codes", 60, "num", False),
            ("data", "modules.col_data", 90, "text", False)], height=4)
        self.module_tree.tag_configure("silent", foreground=MUTED)
        self.module_tree.tag_configure("error", foreground=WARNING_RED)
        self.module_tree.tag_configure("unverified", background="#fff8e1")
        self.module_tree.pack(fill="both", expand=True)
        self.module_tree.bind("<<TreeviewSelect>>", lambda e: self._show_module_details())
        under = ttk.Frame(left)
        under.pack(fill="x", pady=(6, 0))
        ttk.Button(under, text=self.T("modules.show_all"),
                   command=self._show_all_modules).pack(side=self.start)
        # the scan summary sits here, where it has the room (the top row is full of buttons)
        ttk.Label(under, textvariable=self.modules_summary, font=FONT_BOLD).pack(
            side=self.start, padx=12)
        lower = ttk.Frame(pw)
        self.modules_search = self._build_search_bar(lower, "modules")
        self.modules_search["bar"].pack(fill="x", pady=(6, 0))
        self.module_codes_view = CodesView(lower, self.tr,
                                           on_select=lambda c: self._code_selected("modules", c))
        self.module_codes_view.pack(fill="both", expand=True, pady=(6, 0))
        pw.add(left, weight=0)
        pw.add(lower, weight=1)
        return f

    # ---------------------------------------------------------------- web search
    def _build_search_bar(self, parent, tab: str) -> dict:
        """'Search Google' / 'Search YouTube' for the code clicked in a code list."""
        bar = ttk.Frame(parent)
        code_var = tk.StringVar(value=self.U(self.tr("search.pick_code")))
        google = ttk.Button(bar, text=self.T("search.google"), state="disabled",
                            command=lambda: self._web_search(tab, GOOGLE))
        youtube = ttk.Button(bar, text=self.T("search.youtube"), state="disabled",
                             command=lambda: self._web_search(tab, YOUTUBE))
        ttk.Label(bar, textvariable=code_var, font=FONT, foreground=MUTED).pack(side=self.start)
        google.pack(side=self.start, padx=(12, 0) if not self.rtl else (0, 12))
        youtube.pack(side=self.start, padx=6)
        ttk.Checkbutton(bar, text=self.T("search.in_arabic"),
                        variable=self.search_arabic).pack(side=self.start, padx=6)
        return {"bar": bar, "code": None, "code_var": code_var, "buttons": (google, youtube)}

    def _search_parts(self, tab: str) -> dict:
        return self.codes_search if tab == "codes" else self.modules_search

    def _code_selected(self, tab: str, code: str | None):
        parts = self._search_parts(tab)
        parts["code"] = code
        parts["code_var"].set(self.U(self.tr("search.selected", code=code) if code
                                     else self.tr("search.pick_code")))
        for b in parts["buttons"]:
            b.configure(state="normal" if code else "disabled")

    def _web_search(self, tab: str, site: str):
        code = self._search_parts(tab)["code"]
        if not code:
            return
        # the make comes from the VIN, else from the brand picked on the first
        # screen (none for Generic OBD2)
        vehicle = vehicle_for_search(self.vehicle_vin(), self.choice)
        lang = "ar" if self.search_arabic.get() else "en"
        url = search_url(site, search_query(code, vehicle, lang), lang)
        log.info("Web search for %s on %s", code.split("-")[0], site)
        try:
            webbrowser.open(url)
        except Exception:
            log.exception("Could not open the web browser")
            self._set_status(self.tr("search.browser_failed"))

    def _save_search_lang(self):
        self.settings["search_lang"] = "ar" if self.search_arabic.get() else "en"
        save_settings(self.settings)

    def _build_live_tab(self, nb):
        f = ttk.Frame(nb, padding=8)
        pw = ttk.Panedwindow(f, orient="horizontal")
        pw.pack(fill="both", expand=True)

        side = ttk.Frame(pw)
        ttk.Label(side, text=self.U(self.tr("live.params_title"), 46), font=FONT,
                  justify="right" if self.rtl else "left").pack(anchor=self.anchor)
        self.pid_tree = self._make_tree(side, [("name", "live.col_param", 260, "text", True)],
                                        selectmode="extended")
        self.pid_tree.pack(fill="both", expand=True, pady=4)
        btns = ttk.Frame(side)
        btns.pack(fill="x")
        ttk.Button(btns, text=self.T("live.pick_common"), command=self.pick_common_pids).pack(side=self.start)
        self.live_start_btn = ttk.Button(btns, text=self.T("live.start"), command=self.start_live,
                                         style="Accent.TButton", width=9)
        self.live_start_btn.pack(side=self.start, padx=6)
        self.live_stop_btn = ttk.Button(btns, text=self.T("live.stop"), command=self.stop_live, width=9)
        self.live_stop_btn.pack(side=self.start)

        main = ttk.Frame(pw)
        controls = ttk.Frame(main)
        controls.pack(fill="x")
        self.live_rate = tk.StringVar(value=self.T("live.rate_idle"))
        ttk.Label(controls, textvariable=self.live_rate, font=FONT).pack(side=self.start)
        self.live_interval_var = tk.StringVar(value=self.settings.get("live_interval", "0.2"))
        ttk.Spinbox(controls, from_=0.2, to=5.0, increment=0.1, width=6, font=FONT,
                    textvariable=self.live_interval_var).pack(side=self.end)
        ttk.Label(controls, text=self.T("live.interval"), font=FONT).pack(side=self.end, padx=4)

        vp = ttk.Panedwindow(main, orient="vertical")
        vp.pack(fill="both", expand=True, pady=(4, 0))
        table_frame = ttk.Frame(vp)
        self.live_tree = self._make_tree(table_frame, [
            ("name", "live.col_param", 300, "text", True),
            ("value", "live.col_value", 110, "num", False),
            ("unit", "live.col_unit", 110, "text", False),
            ("min", "live.col_min", 90, "num", False),
            ("max", "live.col_max", 90, "num", False)], style="Live.Treeview")
        self.live_tree.tag_configure("odd", background="#f5f7fa")
        self.live_tree.pack(fill="both", expand=True)
        vp.add(table_frame, weight=3)

        graph_frame = ttk.Frame(vp)
        sel = ttk.Frame(graph_frame)
        sel.pack(fill="x", pady=(6, 2))
        self.graph_combos = []
        for i, key in enumerate(("live.graph_line1", "live.graph_line2")):
            ttk.Label(sel, text=self.T(key), font=FONT, foreground=LiveGraph.COLORS[i]).pack(
                side=self.start, padx=(0, 4) if not self.rtl else (4, 0))
            cb = ttk.Combobox(sel, state="readonly", width=30, font=FONT,
                              justify="right" if self.rtl else "left")
            cb.pack(side=self.start, padx=(0, 16) if not self.rtl else (16, 0))
            cb.bind("<<ComboboxSelected>>", lambda ev, idx=i: self._graph_choice(idx))
            self.graph_combos.append(cb)
        self.graph = LiveGraph(graph_frame, self.tr, height=220)
        self.graph.pack(fill="both", expand=True)
        vp.add(graph_frame, weight=2)

        if self.rtl:
            pw.add(main, weight=3)
            pw.add(side, weight=1)
        else:
            pw.add(side, weight=1)
            pw.add(main, weight=3)
        return f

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
        self._show_codes_view()
        self._show_modules()
        self.autoscan.set_progress(self.scan_progress)
        if self.selected_system:
            self.autoscan.select(self.selected_system)
        if self.open_unit:
            self.autoscan.open_unit(self.open_unit)
        self._fill_pid_list()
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
        if lang == self.tr.lang or lang not in LANGUAGES or self.screen == "leaving":
            return
        if self.clear_pending or self.report_busy:
            self.lang_combo.current(list(LANGUAGES).index(self.tr.lang))
            return
        was_live = self.live_running
        self.stop_live()
        self.settings["language"] = lang
        if self.screen == "main":
            self.settings["live_interval"] = self.live_interval_var.get()
        save_settings(self.settings)
        self.tr = Translator(lang)
        self._build_ui()
        self._set_status(self.tr("status.language_changed"))
        if was_live:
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
        for b in (self.read_codes_btn, self.live_start_btn, self.live_stop_btn):
            b.configure(state=state)
        busy = self.clear_pending or self.scan_running or self.quick_running
        has_codes = not plan_quick_erase(self._summary(), self.module_results).empty
        self.erase_btn.configure(state="normal" if connected and not busy and has_codes
                                 else "disabled")
        self.report_btn.configure(state="disabled" if self.report_busy else "normal")
        self.enter_btn.configure(state="normal" if self.selected_system else "disabled")
        self.read_codes_btn.configure(state="normal" if connected and not busy else "disabled")
        self.quick_btn.configure(state="normal" if connected and not busy and not self.connecting
                                 else "disabled")
        self.stop_btn.configure(state="normal" if self.quick_running or self.scan_running
                                else "disabled")
        self.module_stop_btn.configure(state="normal" if self.scan_running else "disabled")
        self.clear_codes_btn.configure(state="disabled" if not connected or busy else "normal")
        self.scan_btn.configure(state="normal" if connected and self.brand and not busy
                                else "disabled")
        selected = self._selected_module_result()
        self.module_clear_btn.configure(
            state="normal" if connected and not busy and selected and selected.answered
            else "disabled")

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
                info = self._collect_info(obd)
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
            self.module_results, self.selected_module_uid = None, None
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
    def _collect_info(obd: ObdClient) -> dict:
        info = {"protocol": obd.protocol.label}
        for key, fn in (("names", obd.read_ecu_names), ("vin", obd.read_vin),
                        ("supported", obd.read_supported_pids),
                        ("odometer", obd.read_odometer),
                        ("battery", obd.battery_voltage)):
            try:
                info[key] = fn()
            except Exception as e:
                log.warning("Reading %s failed: %s", key, e)
                info[key] = None
        try:
            info["mil"] = obd.read_pids([0x01]).get(0x01)
        except Exception:
            info["mil"] = None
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
        vin = self.vehicle_vin()
        if vin and not info.get("vin"):
            vin = self.tr("vehicle.vin_typed", vin=vin)
        self.info_vars["vin"].set(self.U(vin) if vin else self.T("vehicle.not_reported"))
        self.info_vars["protocol"].set(info.get("protocol", "-"))
        self._show_battery(info.get("battery"))
        self.info_vars["mil"].set(self.U(self.tr("footer.mil", value=mil_text(info.get("mil"),
                                                                              self.tr))))
        self.root.after_idle(self._fit_footer)
        self.info_vars["brand"].set(self.U(self._vehicle_line()))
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
        self.worker.submit(lambda: obd.read_dtcs(), self._codes_read, self._error)

    def _codes_read(self, dtcs):
        self.dtcs, self.obd_error_key = dtcs, None
        self._show_codes_view()
        self._set_status(self.tr("status.codes_read", count=len(dtcs)))
        self.nb.select(self.codes_tab)

    def _show_codes_view(self):
        self._show_summary()
        if self.dtcs is None:
            self.codes_summary.set("")
            self.codes_view.show_message(self.tr("codes.not_read"))
            return
        self.codes_summary.set(self.U(codes_summary(self.dtcs, self.tr)))
        if not self.dtcs:
            self.codes_view.show_message(self.tr("codes.none_found"))
            return
        self.codes_view.show_groups(group_dtcs(self.dtcs, self.tr, self.module_label))

    def clear_codes(self, confirm=None):
        """Battery check, then 'confirm(obd)' (default: the OBD2 clear dialog).
        The module clear uses the same battery check with its own dialog."""
        if not self.obd or self.clear_pending or self.scan_running:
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
        if not self.obd or self.clear_pending or self.scan_running or self.quick_running:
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
        self._set_status(tr("status.clearing"))
        bus, brand = self.bus, self.brand

        def ok(result):
            self._finish_clear()
            if self.obd is not obd:
                return
            if plan.obd:
                if result.dtcs is not None:
                    self.dtcs, self.obd_error_key = result.dtcs, None
                elif result.obd_error_key:
                    self.dtcs, self.obd_error_key = None, result.obd_error_key
            self.module_results = apply_result(self.module_results, result)
            self._show_codes_view()
            self._show_modules()
            after = self._summary()
            self._set_status(tr("erase.done", codes=after.total()))
            dialogs.message(self.root, tr, tr("erase.title"), quick_erase_result_body(
                result, after, tr, self.module_label, lambda o: clear_result_text(o, tr)))
        self.worker.submit(lambda: run_quick_erase(obd, bus, brand, plan, confirmed=True),
                           ok, self._clear_failed)

    # ================================================================== Quick Scan
    def quick_scan(self):
        """Vehicle info, OBD2 codes (03, 07, 0A) and, for a brand with module
        data, the module scan. Generic OBD2 mode never runs the module scan."""
        if (not self.obd or self.quick_running or self.scan_running or self.clear_pending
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
            self._show_codes_view()
        if result.modules is not None:
            self.module_results, self.selected_module_uid = result.modules, None
            self._show_modules()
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
        self.nb.select(self.vehicle_tab)

    def stop_scan(self):
        if self.quick_running or self.scan_running:
            self.scan_stop.set()
            self._set_status(self.tr("status.stopping"))

    # ================================================================== modules (UDS / KWP)
    def scan_modules(self):
        if not self.obd or not self.brand or self.scan_running or self.clear_pending:
            return
        self.stop_live()
        self.scan_running = True
        self.scan_stop.clear()
        self._set_connected(True)
        bus, brand, stop = self.bus, self.brand, self.scan_stop

        def progress(i, total, module):            # worker thread: no Tk here
            self.ui_queue.put((self._scan_progress, (i, total, module)))

        def ok(results):
            self.scan_running = False
            if self.bus is not bus or self.closing:
                return
            self.module_results = results
            self._show_modules()
            self._set_connected(True)
            if any(r.status == NOT_SCANNED for r in results):
                self._set_status(self.tr("status.scan_stopped"))
            else:
                self._set_status(self.tr("status.scan_done", total=len(results),
                                         found=sum(1 for r in results if r.answered)))
            self.nb.select(self.modules_tab)

        def err(e):
            self.scan_running = False
            self._set_connected(self.obd is not None)
            self._error(e)

        self.worker.submit(lambda: run_module_scan(bus, brand, stop, progress), ok, err)

    def _scan_progress(self, args):
        i, total, module = args
        if self.scan_running:
            self._set_status(self.tr("status.scanning", module=module.name(self.tr.lang),
                                     n=i + 1, total=total))

    def _module_results_or_plan(self) -> list[ModuleResult]:
        """The scan results, or every known module as 'not scanned' yet."""
        if self.module_results is not None:
            return self.module_results
        return [ModuleResult(m, NOT_SCANNED) for m in (self.brand.modules if self.brand else ())]

    def _selected_module_result(self) -> ModuleResult | None:
        if self.module_results is None or not hasattr(self, "module_tree"):
            return None
        sel = self.module_tree.selection()
        if not sel:
            return None
        uid = int(sel[0])
        return next((r for r in self.module_results if r.module.uid == uid), None)

    def module_code_label(self, uid: int) -> str:
        module = self.brand.module_by_uid(uid) if self.brand else None
        return module_display_label(module, self.tr) if module else f"[{uid:X}]"

    def _show_modules(self):
        self._show_summary()
        tree = self.module_tree
        tree.delete(*tree.get_children())
        results = self._module_results_or_plan()
        for i, r in enumerate(results):
            tags = []
            if not r.module.verified:
                tags.append("unverified")
            if r.status in ("no_answer", "not_scanned"):
                tags.append("silent")
            elif r.status == "error":
                tags.append("error")
            tree.insert("", "end", iid=str(r.module.uid), values=self._row(*module_row(r, self.tr)),
                        tags=tags)
        self.modules_summary.set(self.U(module_summary(results, self.tr))
                                 if self.module_results is not None else "")
        uid = self.selected_module_uid
        if uid is not None and tree.exists(str(uid)):
            tree.selection_set(str(uid))        # triggers _show_module_details
        else:
            self._show_all_modules()

    def _show_all_modules(self):
        self.selected_module_uid = None
        if self.module_tree.selection():
            self.module_tree.selection_remove(*self.module_tree.selection())
        view = self.module_codes_view
        if self.module_results is None:
            view.show_message(self.tr("modules.not_scanned_yet"))
        else:
            dtcs = module_dtcs(self.module_results)
            intro = [("title", self.tr("modules.all_codes"))]
            if not dtcs:
                view.show_message(self.tr("modules.none_found"), intro)
            else:
                view.show_groups(self._module_groups(dtcs), intro)
        self._set_connected(self.obd is not None)

    def _module_groups(self, dtcs):
        return group_dtcs(dtcs, self.tr, self.module_code_label, kinds=MODULE_KINDS,
                          help_prefix=MODULE_HELP, title_prefix="modules.group_title.")

    def _show_module_details(self):
        result = self._selected_module_result()
        if result is None:
            if self.module_results is None and self.module_tree.selection():
                self.module_tree.selection_remove(*self.module_tree.selection())
            self._set_connected(self.obd is not None)
            return
        self.selected_module_uid = result.module.uid
        m, tr = result.module, self.tr
        intro = [("title", module_display_label(m, tr)),
                 ("text", f"{module_status_text(result, tr)}"
                          + (f" - {tr(f'modules.protocol.{result.protocol}')}"
                             if result.protocol else ""))]
        if result.answered:
            intro.append(("title", tr("modules.ident_title")))
            if result.ident:
                intro += [("text", f"{d.name(tr.lang)}: {value}") for d, value in result.ident]
            else:
                intro.append(("muted", tr("modules.no_ident")))
        intro.append(("muted", tr("modules.source", source=m.source)))
        if m.notes:
            intro.append(("muted", m.notes))
        view = self.module_codes_view
        if not result.answered:
            view.show_message(tr("modules.not_found_detail") if result.status == "no_answer"
                              else tr("modules.not_scanned_yet"), intro)
        elif not result.dtcs:
            view.show_message(tr("modules.no_codes"), intro)
        else:
            view.show_groups(self._module_groups(result.dtcs), intro)
        self._set_connected(self.obd is not None)

    def clear_module_codes(self):
        result = self._selected_module_result()
        if not self.obd or result is None or not result.answered:
            return
        self.clear_codes(confirm=lambda obd: self._confirm_clear_module(obd, result))

    def _confirm_clear_module(self, obd: ObdClient, result: ModuleResult):
        tr, module = self.tr, result.module
        body = module_clear_body(module, tr)
        choice = dialogs.ask(self.root, tr, tr("clear.module_title"), body,
                             [("clear", tr("clear.confirm")), ("cancel", tr("dialog.cancel"))],
                             icon="warning", default="cancel", cancel="cancel", width=78)
        if choice != "clear" or self.obd is not obd:
            self._finish_clear(tr("status.clear_cancelled"))
            return
        self._set_status(tr("status.clearing"))
        bus, brand = self.bus, self.brand

        def job():
            outcome = clear_module(bus, result, confirmed=True)
            return outcome, scan_module(bus, module, brand.data_ids)   # read again

        def ok(res):
            outcome, fresh = res
            self._finish_clear()
            if self.module_results is not None:
                self.module_results = [fresh if r.module.uid == module.uid else r
                                       for r in self.module_results]
            self._show_modules()
            line = tr("clear.result_line", module=module_display_label(module, tr),
                      result=clear_result_text(outcome, tr))
            dialogs.message(self.root, tr, tr("clear.result_title"),
                            module_clear_result_body(module, outcome, fresh, line, tr))
        self.worker.submit(job, ok, self._clear_failed)

    # ================================================================== live data
    def _supported_live_pids(self) -> list[int]:
        if not self.obd or self.obd.engine_ecu is None:
            return []
        sup = self.obd.supported.get(self.obd.engine_ecu, set())
        return [pid for pid in sorted(sup) if pid in PIDS and PIDS[pid].live]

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
                                                   unit_name(PIDS[pid].unit, self.tr), "", ""))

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
        self.graph.set_series(idx, key, pid_name(key, self.tr), unit_name(PIDS[key].unit, self.tr))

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
        obd, stop, ui = self.obd, self.live_stop, self.ui_queue
        self._set_status(self.tr("status.live_running"))

        def loop():
            starts = []
            missed_cycles = 0
            empty_since = None
            while not stop.is_set():
                cycle_start = time.monotonic()
                vals = obd.read_pids(pids, cancel_event=stop)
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
                pid_name(pid, self.tr), format_value(v), unit_name(PIDS[pid].unit, self.tr), mn, mx))

    # ================================================================== report
    def save_report(self):
        """Report details form -> VIN question -> file name -> PDF. The report
        is built from the same scan summary as the Vehicle tab."""
        if self.report_busy:
            return
        if not self.info and self.dtcs is None and self.module_results is None:
            dialogs.message(self.root, self.tr, self.tr("report.save_title"),
                            self.tr("report.no_data"))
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
            vin=self.vehicle_vin(), odometer=self.info.get("odometer"),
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
