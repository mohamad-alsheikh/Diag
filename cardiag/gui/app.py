"""Desktop GUI (tkinter, which comes with Python - nothing extra to install).

All talking to the car happens on one background 'worker' thread so the window
never freezes. Results come back to the window through a queue.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from .. import __version__
from ..applog import LOG_DIR, setup_logging
from ..j2534 import PYTHON_BITS, J2534Error, list_devices
from ..j2534 import constants as J2534
from ..obd import ObdCommunicationError, PIDS, PROTOCOLS, ObdClient
from ..sim import SimulatedCanBus
from .validation import battery_voltage_warning, live_data_loss_check_due, parse_poll_interval

log = logging.getLogger("cardiag.gui")

SIM_LABEL = "Simulator (no car needed)"
AUTO_LABEL = "Auto detect"
COMMON_PIDS = [0x0C, 0x0D, 0x05, 0x04, 0x11, 0x06, 0x07, 0x08, 0x09, 0x0B,
               0x0F, 0x10, 0x0E, 0x42, 0x5C, 0x2F, 0x46, 0x33]
KIND_COLORS = {"Stored": "#c62828", "Pending": "#ef6c00", "Permanent": "#6a1b9a"}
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
    def __init__(self, root: tk.Tk):
        self.root = root
        self.ui_queue: queue.Queue = queue.Queue()
        self.worker = Worker(self.ui_queue)
        self.worker.start()
        self.bus = None
        self.obd: ObdClient | None = None
        self.live_stop = threading.Event()
        self.live_running = False
        self.clear_pending = False
        self.closing = False
        self.connecting = False
        self.close_timeout_id = None
        self.ui_poll_after_id = None
        self.live_stats: dict[int, list] = {}
        self.devices = []

        root.title(f"CarDiag {__version__} - OBD2 diagnostics")
        root.geometry("1150x720")
        root.minsize(900, 560)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.show_raw = tk.BooleanVar(value=False)
        self.show_raw_flag = False   # copy of show_raw that background threads may read
        self.show_raw.trace_add("write", lambda *_: setattr(
            self, "show_raw_flag", bool(self.show_raw.get())))
        self.status_var = tk.StringVar(value="Not connected")
        self.batt_var = tk.StringVar(value="Battery: --")

        self._build_connection_bar()
        self._build_tabs()
        ttk.Label(root, textvariable=self.status_var, relief="sunken", anchor="w",
                  padding=(8, 3)).pack(side="bottom", fill="x")

        handler = QueueLogHandler(self)
        logging.getLogger("cardiag").addHandler(handler)
        self.refresh_devices()
        self._set_connected(False)
        self.ui_poll_after_id = self.root.after(50, self._poll_ui)

    # ================================================================== layout
    def _build_connection_bar(self):
        bar = ttk.Frame(self.root, padding=(8, 8, 8, 4))
        bar.pack(side="top", fill="x")
        ttk.Label(bar, text="Interface:").pack(side="left")
        self.dev_combo = ttk.Combobox(bar, state="readonly", width=48)
        self.dev_combo.pack(side="left", padx=(4, 2))
        ttk.Button(bar, text="Refresh", command=self.refresh_devices, width=8).pack(side="left")
        ttk.Label(bar, text="Protocol:").pack(side="left", padx=(14, 0))
        self.proto_combo = ttk.Combobox(bar, state="readonly", width=24,
                                        values=[AUTO_LABEL] + [p.label for p in PROTOCOLS])
        self.proto_combo.current(0)
        self.proto_combo.pack(side="left", padx=4)
        self.connect_btn = ttk.Button(bar, text="Connect", command=self.toggle_connect, width=12)
        self.connect_btn.pack(side="left", padx=8)
        ttk.Label(bar, textvariable=self.batt_var, font=("Segoe UI", 10, "bold")).pack(side="right")

    def _build_tabs(self):
        nb = ttk.Notebook(self.root)
        nb.pack(fill="both", expand=True, padx=8, pady=4)
        self.nb = nb
        self._build_vehicle_tab(nb)
        self._build_codes_tab(nb)
        self._build_live_tab(nb)
        self._build_log_tab(nb)

    def _build_vehicle_tab(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="  Vehicle  ")
        self.info_vars = {k: tk.StringVar(value="-") for k in
                          ("VIN", "Protocol", "Battery", "MIL / codes", "Interface")}
        grid = ttk.Frame(f)
        grid.pack(anchor="w")
        for i, (k, v) in enumerate(self.info_vars.items()):
            ttk.Label(grid, text=k + ":", font=("Segoe UI", 10, "bold")).grid(
                row=i, column=0, sticky="w", pady=3, padx=(0, 12))
            font = ("Consolas", 13, "bold") if k == "VIN" else ("Segoe UI", 10)
            ttk.Label(grid, textvariable=v, font=font).grid(row=i, column=1, sticky="w")
        ttk.Label(f, text="Modules that answered (OBD2):",
                  font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(16, 4))
        self.ecu_tree = ttk.Treeview(f, columns=("id", "name", "pids"), show="headings", height=6)
        for c, t, w in (("id", "CAN ID", 110), ("name", "Name", 320), ("pids", "Live PIDs", 100)):
            self.ecu_tree.heading(c, text=t)
            self.ecu_tree.column(c, width=w, anchor="w")
        self.ecu_tree.pack(anchor="w", fill="x")
        self.refresh_info_btn = ttk.Button(f, text="Read vehicle info again",
                                           command=self.read_vehicle_info)
        self.refresh_info_btn.pack(anchor="w", pady=10)

    def _build_codes_tab(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="  Fault codes  ")
        top = ttk.Frame(f)
        top.pack(fill="x")
        self.read_codes_btn = ttk.Button(top, text="Read codes", command=self.read_codes, width=14)
        self.read_codes_btn.pack(side="left")
        self.clear_codes_btn = ttk.Button(top, text="Clear codes...", command=self.clear_codes, width=14)
        self.clear_codes_btn.pack(side="left", padx=6)
        self.codes_summary = tk.StringVar(value="")
        ttk.Label(top, textvariable=self.codes_summary).pack(side="left", padx=12)

        cols = ("code", "kind", "module", "desc")
        self.codes_tree = ttk.Treeview(f, columns=cols, show="headings")
        for c, t, w in (("code", "Code", 80), ("kind", "Type", 90),
                        ("module", "Module", 220), ("desc", "Description", 600)):
            self.codes_tree.heading(c, text=t)
            self.codes_tree.column(c, width=w, anchor="w", stretch=(c == "desc"))
        for kind, color in KIND_COLORS.items():
            self.codes_tree.tag_configure(kind, foreground=color)
        sb = ttk.Scrollbar(f, orient="vertical", command=self.codes_tree.yview)
        self.codes_tree.configure(yscrollcommand=sb.set)
        self.codes_tree.pack(side="left", fill="both", expand=True, pady=(8, 0))
        sb.pack(side="right", fill="y", pady=(8, 0))

    def _build_live_tab(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="  Live data  ")
        pw = ttk.Panedwindow(f, orient="horizontal")
        pw.pack(fill="both", expand=True)

        left = ttk.Frame(pw)
        pw.add(left, weight=1)
        ttk.Label(left, text="Supported parameters (Ctrl/Shift-click to pick):").pack(anchor="w")
        self.pid_tree = ttk.Treeview(left, columns=("name",), show="headings", selectmode="extended")
        self.pid_tree.heading("name", text="Parameter")
        self.pid_tree.pack(fill="both", expand=True, pady=4)
        btns = ttk.Frame(left)
        btns.pack(fill="x")
        ttk.Button(btns, text="Pick common", command=self.pick_common_pids).pack(side="left")
        self.live_start_btn = ttk.Button(btns, text="Start", command=self.start_live, width=10)
        self.live_start_btn.pack(side="left", padx=6)
        self.live_stop_btn = ttk.Button(btns, text="Stop", command=self.stop_live, width=10)
        self.live_stop_btn.pack(side="left")

        right = ttk.Frame(pw)
        pw.add(right, weight=2)
        controls = ttk.Frame(right)
        controls.pack(fill="x")
        self.live_rate = tk.StringVar(value="Refresh rate: -- Hz")
        ttk.Label(controls, textvariable=self.live_rate).pack(side="left")
        ttk.Label(controls, text="Cycle interval (s):").pack(side="right", padx=(8, 3))
        self.live_interval_var = tk.StringVar(value="0.2")
        ttk.Spinbox(controls, from_=0.2, to=5.0, increment=0.1, width=6,
                    textvariable=self.live_interval_var).pack(side="right")
        cols = ("name", "value", "unit", "min", "max")
        self.live_tree = ttk.Treeview(right, columns=cols, show="headings")
        for c, t, w, a in (("name", "Parameter", 260, "w"), ("value", "Value", 110, "e"),
                           ("unit", "Unit", 60, "w"), ("min", "Min", 90, "e"), ("max", "Max", 90, "e")):
            self.live_tree.heading(c, text=t)
            self.live_tree.column(c, width=w, anchor=a)
        style = ttk.Style()
        style.configure("Live.Treeview", font=("Segoe UI", 11), rowheight=26)
        self.live_tree.configure(style="Live.Treeview")
        self.live_tree.pack(fill="both", expand=True, pady=4)

    def _build_log_tab(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="  Log  ")
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Checkbutton(top, text="Show raw traffic (requests, replies, CAN frames)", variable=self.show_raw).pack(side="left")
        ttk.Button(top, text="Open log folder", command=self.open_log_folder).pack(side="right")
        self.log_text = ScrolledText(f, height=10, font=("Consolas", 9), state="disabled")
        self.log_text.pack(fill="both", expand=True, pady=(6, 0))

    # ================================================================== plumbing
    def _poll_ui(self):
        self.ui_poll_after_id = None
        try:
            for _ in range(200):
                fn, arg = self.ui_queue.get_nowait()
                fn(arg)
        except queue.Empty:
            pass
        if not self.closing:
            self.ui_poll_after_id = self.root.after(50, self._poll_ui)

    def _append_log(self, line: str):
        t = self.log_text
        t.configure(state="normal")
        t.insert("end", line + "\n")
        if int(t.index("end-1c").split(".")[0]) > 3000:
            t.delete("1.0", "1000.0")
        t.see("end")
        t.configure(state="disabled")

    def _error(self, e: Exception):
        if self.closing:
            return
        lost_codes = (J2534.ERR_DEVICE_NOT_CONNECTED, J2534.ERR_INVALID_DEVICE_ID,
                      J2534.ERR_INVALID_CHANNEL_ID)
        if isinstance(e, ObdCommunicationError) or (
                isinstance(e, J2534Error) and e.code in lost_codes):
            message = str(e)
            self.status_var.set("Connection lost; closing the diagnostic channel...")
            messagebox.showwarning("Connection lost", message)
            self.disconnect(then=lambda _: self.status_var.set(f"Connection lost: {message}"))
            return
        self.status_var.set(f"Error: {e}")
        messagebox.showerror("CarDiag", str(e))

    def _set_connected(self, connected: bool):
        state = "normal" if connected else "disabled"
        for b in (self.read_codes_btn, self.clear_codes_btn, self.live_start_btn,
                  self.live_stop_btn, self.refresh_info_btn):
            b.configure(state=state)
        self.clear_codes_btn.configure(state=("disabled" if not connected or self.clear_pending
                                              else "normal"))
        self.connect_btn.configure(text="Disconnect" if connected else "Connect")
        combo_state = "disabled" if connected else "readonly"
        self.dev_combo.configure(state=combo_state)
        self.proto_combo.configure(state=combo_state)

    def open_log_folder(self):
        os.makedirs(LOG_DIR, exist_ok=True)
        os.startfile(LOG_DIR)

    # ================================================================== connection
    def refresh_devices(self):
        self.devices = list_devices()
        labels = []
        for d in self.devices:
            lab = d.label()
            if not d.loadable:
                lab += "  [cannot use: see log]"
                log.warning("%s: %s", d.name, d.problem)
            labels.append(lab)
        labels.append(SIM_LABEL)
        self.dev_combo.configure(values=labels)
        first_ok = next((i for i, d in enumerate(self.devices) if d.loadable), len(self.devices))
        self.dev_combo.current(first_ok)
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
        proto_idx = self.proto_combo.current()
        option = None if proto_idx <= 0 else PROTOCOLS[proto_idx - 1]
        if idx < len(self.devices):
            dev = self.devices[idx]
            if not dev.loadable:
                messagebox.showerror("CarDiag", dev.problem)
                return
            from ..transport.j2534_bus import J2534CanBus

            def make_bus():
                return J2534CanBus(dev.dll_path, dev.name)
            iface = dev.label()
        else:
            make_bus = SimulatedCanBus
            iface = SIM_LABEL

        self.connect_btn.configure(state="disabled")
        self.status_var.set("Connecting... (trying CAN speeds)")
        self.connecting = True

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
            self.connect_btn.configure(state="normal")
            self._set_connected(True)
            self.info_vars["Interface"].set(iface)
            self._show_info(info)
            self.status_var.set(f"Connected: {opt.label}")
            self.read_codes()

        def err(e):
            self.connecting = False
            if self.closing:
                self._finish_close()
                return
            self.connect_btn.configure(state="normal")
            self._error(e)

        self.worker.submit(job, ok, err)

    @staticmethod
    def _collect_info(obd: ObdClient) -> dict:
        info = {"protocol": obd.protocol.label}
        for key, fn in (("names", obd.read_ecu_names), ("vin", obd.read_vin),
                        ("supported", obd.read_supported_pids),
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
        info["ecus"] = [(e, obd.ecu_label(e), len(obd.supported.get(e, ()))) for e in obd.ecus]
        return info

    def _show_info(self, info: dict):
        self.info_vars["VIN"].set(info.get("vin") or "(not reported)")
        self.info_vars["Protocol"].set(info.get("protocol", "-"))
        batt = info.get("battery")
        txt = f"{batt:.2f} V" if batt else "--"
        self.info_vars["Battery"].set(txt)
        self.batt_var.set(f"Battery: {txt}")
        self.info_vars["MIL / codes"].set(info.get("mil") or "-")
        self.ecu_tree.delete(*self.ecu_tree.get_children())
        for ecu_id, label, npids in info.get("ecus", []):
            self.ecu_tree.insert("", "end", values=(f"{ecu_id:X}", label, npids))
        self._fill_pid_list()

    def read_vehicle_info(self):
        self.stop_live()
        self.status_var.set("Reading vehicle info...")
        obd = self.obd
        self.worker.submit(lambda: self._collect_info(obd),
                           lambda info: (self._show_info(info), self.status_var.set("Vehicle info updated")),
                           self._error)

    def disconnect(self, then=None):
        self.stop_live()
        self.clear_pending = False
        bus, self.bus, self.obd = self.bus, None, None
        self._set_connected(False)
        self.status_var.set("Disconnected")
        self.batt_var.set("Battery: --")

        def job():
            if bus:
                bus.shutdown()
        self.worker.submit(job, then, lambda e: then and then(None))

    def on_close(self):
        if self.closing:
            return
        self.closing = True
        self.connect_btn.configure(state="disabled")
        self.stop_live()
        if self.obd is not None or self.bus is not None:
            self.close_timeout_id = self.root.after(5000, self._force_close)
            self.disconnect(then=lambda _: self._finish_close())
        elif self.connecting:
            self.close_timeout_id = self.root.after(5000, self._force_close)
            self.status_var.set("Closing after the connection attempt finishes...")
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
        self.stop_live()
        self.status_var.set("Reading fault codes...")
        obd = self.obd
        self.worker.submit(lambda: obd.read_dtcs(), self._show_codes, self._error)

    def _show_codes(self, dtcs):
        self.codes_tree.delete(*self.codes_tree.get_children())
        for d in dtcs:
            self.codes_tree.insert("", "end", values=(d.code, d.kind, d.ecu_name, d.description),
                                   tags=(d.kind,))
        counts = {k: sum(1 for d in dtcs if d.kind == k) for k in KIND_COLORS}
        summary = ", ".join(f"{v} {k.lower()}" for k, v in counts.items())
        self.codes_summary.set(summary if dtcs else "No fault codes found")
        self.status_var.set(f"Fault codes read: {len(dtcs)}")
        self.nb.select(1)

    def clear_codes(self):
        if not self.obd or self.clear_pending:
            return
        self.stop_live()
        self.clear_pending = True
        self._set_connected(True)
        self.status_var.set("Checking battery voltage before clearing codes...")
        obd = self.obd

        def voltage_read(value):
            if self.closing or self.obd is not obd:
                return
            warning = battery_voltage_warning(value)
            if warning and not messagebox.askyesno("Battery voltage warning", warning, icon="warning"):
                self._finish_clear("Clear cancelled; battery voltage needs attention.")
                return
            self._confirm_clear_codes(obd)

        self.worker.submit(obd.battery_voltage, voltage_read, self._clear_failed)

    def _confirm_clear_codes(self, obd: ObdClient):
        if not messagebox.askyesno(
                "Clear fault codes",
                "Ignition must be ON and the engine OFF.\n\n"
                "This erases stored and pending codes, freeze-frame data and the "
                "readiness monitors in every emissions module.\n"
                "Permanent codes stay until the car proves the fault is fixed.\n\n"
                "Continue?", icon="warning"):
            self._finish_clear("Clear cancelled.")
            return
        self.status_var.set("Clearing codes...")

        def ok(result):
            self._finish_clear()
            if not result:
                messagebox.showwarning("Clear codes", "No module confirmed the clear.")
            else:
                lines = [f"{obd.ecu_label(e)}: {r}" for e, r in result.items()]
                messagebox.showinfo("Clear codes", "\n".join(lines))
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
            self.status_var.set(status)

    # ================================================================== live data
    def _fill_pid_list(self):
        self.pid_tree.delete(*self.pid_tree.get_children())
        if not self.obd or self.obd.engine_ecu is None:
            return
        sup = self.obd.supported.get(self.obd.engine_ecu, set())
        for pid in sorted(sup):
            p = PIDS.get(pid)
            if p and p.live:
                self.pid_tree.insert("", "end", iid=str(pid), values=(f"{p.name}  ({pid:02X})",))
        self.pick_common_pids()

    def pick_common_pids(self):
        items = [str(p) for p in COMMON_PIDS if self.pid_tree.exists(str(p))]
        self.pid_tree.selection_set(items)

    def start_live(self):
        if self.live_running or not self.obd:
            return
        pids = [int(i) for i in self.pid_tree.selection()]
        if not pids:
            messagebox.showinfo("Live data", "Pick at least one parameter on the left.")
            return
        try:
            interval = parse_poll_interval(self.live_interval_var.get())
        except ValueError as e:
            messagebox.showerror("Live data", str(e))
            return
        pids.sort(key=lambda p: COMMON_PIDS.index(p) if p in COMMON_PIDS else 100 + p)
        self.live_tree.delete(*self.live_tree.get_children())
        self.live_stats = {}
        for pid in pids:
            p = PIDS[pid]
            self.live_tree.insert("", "end", iid=str(pid), values=(p.name, "...", p.unit, "", ""))
        self.live_stop.clear()
        self.live_running = True
        obd, stop, ui = self.obd, self.live_stop, self.ui_queue
        self.status_var.set("Live data running")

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
                ui.put((self._update_live, (vals, rate)))
                empty_seconds = time.monotonic() - empty_since if empty_since is not None else 0.0
                if live_data_loss_check_due(missed_cycles, empty_seconds):
                    if obd.connection_check(timeout=0.3):
                        missed_cycles = 0
                        empty_since = None
                    else:
                        raise ObdCommunicationError(
                            "The vehicle stopped responding to live-data requests. Check the ignition, "
                            "cable connection and vehicle battery.")
                remaining = interval - (time.monotonic() - cycle_start)
                if stop.wait(max(0.0, remaining)):
                    break
            return None

        def done(_):
            self.live_running = False
            if not self.closing:
                self.live_rate.set("Refresh rate: stopped")

        def err(e):
            self.live_running = False
            self.live_rate.set("Refresh rate: stopped")
            self._error(e)
        self.worker.submit(loop, done, err)

    def stop_live(self):
        self.live_stop.set()

    def _update_live(self, arg):
        vals, rate = arg
        if self.live_stop.is_set():
            return
        self.live_rate.set(f"Refresh rate: {rate:.1f} Hz")
        for pid, v in vals.items():
            if not self.live_tree.exists(str(pid)):
                continue
            p = PIDS[pid]
            mn = mx = ""
            if isinstance(v, (int, float)):
                st = self.live_stats.setdefault(pid, [v, v])
                st[0], st[1] = min(st[0], v), max(st[1], v)
                mn, mx = st
            self.live_tree.item(str(pid), values=(p.name, v, p.unit, mn, mx))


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
