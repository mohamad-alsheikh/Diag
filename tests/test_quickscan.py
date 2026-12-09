"""Quick Scan with the simulator: session states, the scan itself, the
"systems scanned" summary, and the window flow (generic OBD2 and Toyota)."""

import os
import tempfile
import time
import unittest
from threading import Event
from unittest.mock import patch

from cardiag import quickscan as qs
from cardiag.brand_index import find_brand
from cardiag.diag import ERROR, MODULE_KINDS, NO_ANSWER, NOT_SCANNED, OK, load_brand
from cardiag.i18n import Translator, load_strings
from cardiag.obd import ObdClient
from cardiag.presentation import KIND_ORDER, group_dtcs, module_dtcs, unit_code_groups
from cardiag.sim import SimulatedCanBus


def identify(obd):
    from cardiag.gui.app import App
    return App._collect_info(obd)


def refuse_codes(diag):
    """Make a simulated module answer, but refuse to give its codes."""
    original = diag.handle

    def handle(req):
        if req[0] in (0x18, 0x19):
            return bytes([0x7F, req[0], 0x22])
        return original(req)
    diag.handle = handle


def mute_all(bus):
    for ecu in bus.ecus:
        ecu.mute = True


class ScanTestBase(unittest.TestCase):
    def setUp(self):
        self.bus = SimulatedCanBus()
        self.obd = ObdClient(self.bus)
        self.obd.connect()
        self.toyota = load_brand("toyota")
        self.tr = Translator("en")

    def tearDown(self):
        self.bus.shutdown()

    def scan(self, brand, cancel=None, progress=None):
        return qs.run_quick_scan(self.obd, self.bus, brand, identify, cancel, progress)

    def summary(self, result, brand, tr=None):
        return qs.build_summary(result.info, result.dtcs, result.obd_error_key, result.modules,
                                brand, tr or self.tr)


class SessionTextTests(unittest.TestCase):
    def test_every_state_has_texts_in_both_languages(self):
        for lang in ("en", "ar"):
            strings = load_strings(lang)
            for state in qs.STATES:
                for prefix in ("session.chip.", "session.state.", "session.next."):
                    self.assertTrue(strings.get(prefix + state), f"{lang}: {prefix}{state}")
            for key in ("failed_connect", "failed_scan", "connection_lost"):
                self.assertIn(f"session.next.{key}", strings)
            for result in (qs.SYS_OK, qs.SYS_FAULTS, qs.SYS_NO_ANSWER, qs.SYS_NOT_SCANNED,
                           qs.SYS_ERROR):
                self.assertIn(f"summary.result.{result}", strings)

    def test_status_texts(self):
        tr = Translator("en")
        msg, nxt = qs.status_texts(qs.SessionStatus(qs.CONNECTED, "CAN 11-bit 500 kbit/s"), tr)
        self.assertEqual(msg, "Connected to the car: CAN 11-bit 500 kbit/s")
        self.assertEqual(nxt, tr("session.next.connected"))
        _, nxt = qs.status_texts(qs.SessionStatus(qs.FAILED, "x", "session.next.connection_lost"),
                                 tr)
        self.assertEqual(nxt, tr("session.next.connection_lost"))
        self.assertTrue(qs.SessionStatus(qs.SCANNING).busy)
        self.assertFalse(qs.SessionStatus(qs.COMPLETE).busy)

    def test_silent_module_is_never_called_not_equipped(self):
        for lang, words in (("en", ("equipped", "not fitted", "not installed")),
                            ("ar", ("غير مجهز", "غير مركب", "غير موجود"))):
            text = load_strings(lang)["summary.result.no_answer"]
            for w in words:
                self.assertNotIn(w, text.lower())


class QuickScanTests(ScanTestBase):
    def test_obd_only_mode_never_runs_the_module_scan(self):
        with patch.object(qs, "run_module_scan", side_effect=AssertionError("module scan")):
            result = self.scan(None)
        self.assertEqual(qs.scan_steps(None), (qs.IDENTIFY, qs.OBD_CODES))
        self.assertFalse(result.used_module_scan)
        self.assertIsNone(result.modules)
        for ecu in (self.bus.abs, self.bus.airbag, self.bus.body):
            self.assertEqual(ecu.diag.requests, [], ecu.name)     # no module traffic at all
        self.assertEqual(qs.scan_outcome(result), qs.COMPLETE)
        summary = self.summary(result, None)
        self.assertEqual({r.section for r in summary.rows}, {"obd"})
        rows = {r.target: r for r in summary.rows}
        # engine: P0301 + P0171 stored, P0420 pending, P0301 permanent
        self.assertEqual((rows[0x7E8].result, rows[0x7E8].count), (qs.SYS_FAULTS, 4))
        self.assertEqual((rows[0x7E9].result, rows[0x7E9].count), (qs.SYS_FAULTS, 1))
        # the engine's warning light is on: only the engine row carries it
        self.assertEqual([r.target for r in summary.rows if r.mil_on], [0x7E8])

    def test_toyota_scan_success(self):
        steps = []
        result = self.scan(self.toyota, progress=lambda *a: steps.append(a[0]))
        self.assertEqual(steps[:2], [qs.IDENTIFY, qs.OBD_CODES])
        self.assertIn(qs.MODULES, steps)
        self.assertTrue(result.used_module_scan)
        self.assertEqual(len(result.modules), len(self.toyota.modules))
        self.assertEqual(result.info["vin"], "JTDBR32E720123456")
        statuses = {r.module.role: r.status for r in result.modules}
        self.assertEqual(statuses["abs"], OK)
        self.assertEqual(statuses["cluster"], NO_ANSWER)         # simulated silent module
        self.assertFalse(result.connection_lost)
        self.assertEqual(qs.scan_outcome(result), qs.COMPLETE)
        summary = self.summary(result, self.toyota)
        cluster = next(r for r in summary.section("modules")
                       if r.target == next(m.uid for m in self.toyota.modules
                                           if m.role == "cluster"))
        self.assertEqual((cluster.result, cluster.count), (qs.SYS_NO_ANSWER, None))
        abs_row = next(r for r in summary.section("modules") if r.name.startswith("ABS"))
        self.assertEqual((abs_row.result, abs_row.count), (qs.SYS_FAULTS, 3))

    def test_totals_match_the_details(self):
        result = self.scan(self.toyota)
        for lang in ("en", "ar"):
            tr = Translator(lang)
            summary = self.summary(result, self.toyota, tr)
            self.assertEqual(summary.total(), sum(len(r.codes) for r in summary.rows))
            for row in summary.rows:          # each row = its own list of codes
                if row.count is None:
                    continue
                shown = sum(len(m.codes) for g in unit_code_groups(row, tr) for m in g.modules)
                self.assertEqual(row.count, shown, row.name)
            # the OBD2 and module views still show the same codes, only once per unit
            obd_groups = group_dtcs(result.dtcs, tr, str)
            mod_groups = group_dtcs(module_dtcs(result.modules), tr, str, kinds=MODULE_KINDS)
            seen = {(r.code, g.kind) for g in obd_groups + mod_groups for m in g.modules
                    for r in m.codes}
            merged = {(d.code, d.kind) for row in summary.rows for d in row.codes}
            self.assertEqual(seen, merged)

    def test_partial_when_a_module_cannot_be_read(self):
        refuse_codes(self.bus.abs.diag)
        result = self.scan(self.toyota)
        abs_result = next(r for r in result.modules if r.module.role == "abs")
        self.assertEqual(abs_result.status, ERROR)
        self.assertEqual(qs.scan_outcome(result), qs.PARTIAL)
        row = next(r for r in self.summary(result, self.toyota).rows
                   if r.target == abs_result.module.uid)
        self.assertEqual(row.result, qs.SYS_ERROR)
        self.assertIsNone(row.count)
        self.assertTrue(row.answered)                    # it replied, then refused
        self.assertIn(self.tr("errors.module_codes_refused"), row.note)   # translated
        self.assertNotIn("NRC", row.note)

    def test_negative_obd_code_reply_is_could_not_read(self):
        from cardiag.obd import ObdError
        with patch.object(self.obd, "read_dtcs",
                          side_effect=ObdError("refused", key="codes_refused")):
            result = self.scan(self.toyota)
        self.assertEqual(qs.scan_outcome(result), qs.PARTIAL)
        rows = [r for r in self.summary(result, self.toyota).rows if r.obd_ecu is not None]
        self.assertTrue(rows)
        # OBD2 could not be read; a unit the module scan read still shows its codes
        for r in rows:
            expected = qs.SYS_FAULTS if r.module_count else qs.SYS_ERROR
            self.assertEqual(r.result, expected, r.name)
        self.assertTrue(any(r.result == qs.SYS_FAULTS for r in rows))
        self.assertTrue(all(self.tr("errors.codes_refused") in r.note for r in rows))

    def test_no_response_from_the_car(self):
        mute_all(self.bus)
        with patch.object(qs, "run_module_scan", side_effect=AssertionError("module scan")):
            result = self.scan(self.toyota)
        self.assertIsNone(result.dtcs)
        self.assertEqual(result.obd_error_key, "codes_no_response")
        self.assertTrue(result.connection_lost)
        self.assertEqual(qs.scan_outcome(result), qs.FAILED)
        summary = self.summary(result, self.toyota)
        obd_rows = [r for r in summary.rows if r.obd_ecu is not None]
        self.assertTrue(obd_rows)
        self.assertTrue(all(r.result == qs.SYS_NO_ANSWER for r in obd_rows))
        self.assertTrue(all(r.result == qs.SYS_NOT_SCANNED
                            for r in summary.rows if r.obd_ecu is None))
        self.assertEqual(summary.answered, 0)            # nothing replied
        self.assertEqual(summary.total(), 0)

    def test_cancel_during_the_module_scan(self):
        cancel = Event()

        def progress(step, module, n, total):
            if step == qs.MODULES and n == 3:
                cancel.set()
        result = self.scan(self.toyota, cancel, progress)
        self.assertTrue(result.cancelled)
        self.assertEqual([r.status for r in result.modules[3:]],
                         [NOT_SCANNED] * (len(result.modules) - 3))
        self.assertEqual(qs.scan_outcome(result), qs.PARTIAL)
        self.assertIsNotNone(result.dtcs)                 # what was read is kept

    def test_cancel_before_anything_is_read(self):
        cancel = Event()
        cancel.set()
        result = self.scan(self.toyota, cancel)
        self.assertTrue(result.cancelled)
        self.assertIsNone(result.info)
        self.assertEqual(qs.scan_outcome(result), qs.PARTIAL)

    def test_connection_lost_during_the_module_scan(self):
        def progress(step, module, n, total):
            if step == qs.MODULES and n == 3:
                mute_all(self.bus)                       # cable pulled at module 3
        result = self.scan(self.toyota, progress=progress)
        self.assertTrue(result.connection_lost)
        self.assertEqual(qs.scan_outcome(result), qs.PARTIAL)
        # modules after the loss are "not scanned", never "no answer"
        self.assertNotIn(NO_ANSWER, [r.status for r in result.modules])
        self.assertEqual([r.status for r in result.modules[:2]], [OK, OK])


class QuickScanWindowTests(unittest.TestCase):
    """The real window (hidden) driven through the simulator."""

    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"no display: {e}")
        self.root.withdraw()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"CARDIAG_SETTINGS_DIR": self.tmp.name})
        self.env.start()
        from cardiag.gui import app as app_mod
        offline = patch.object(app_mod.App, "internet_check", staticmethod(lambda: False))
        offline.start()
        self.addCleanup(offline.stop)
        with patch.object(app_mod, "list_devices", return_value=[]):
            self.app = app_mod.App(self.root, {"language": "en"})

    def tearDown(self):
        self.app.on_close()
        for _ in range(100):
            try:
                self.root.update()
            except Exception:
                break
            time.sleep(0.02)
        self.env.stop()
        self.tmp.cleanup()

    def wait(self, cond, timeout=30):
        end = time.monotonic() + timeout
        while not cond():
            if time.monotonic() > end:
                self.fail(f"timed out, session is {self.app.session}")
            self.root.update()
            time.sleep(0.02)

    def start(self, brand_key):
        """Brand -> step 2: connect to the simulator -> Continue -> step 3.
        Suppress the automatic scan so each test controls its own scan timing."""
        app = self.app
        app.choose_brand(find_brand(app.brand_entries, brand_key) if brand_key else None)
        self.assertEqual(app.session.state, qs.DISCONNECTED)
        app.connect()                                   # the simulator is the only interface
        self.wait(lambda: app.session.state == qs.CONNECTED)
        app.read_vin()                                 # Connect does not read it
        self.wait(lambda: not app.vin_reading)
        with patch.object(app, "quick_scan"):
            app.continue_to_main()
        self.assertEqual(app.screen, "main")
        self.assertEqual(app.session.state, qs.CONNECTED)
        self.assertEqual(str(app.quick_btn["state"]), "normal")

    def scan(self):
        self.app.quick_scan()
        self.assertTrue(self.app.session.busy)
        self.wait(lambda: not self.app.quick_running and not self.app.session.busy)

    def rows(self):
        t = self.app.systems_tree
        return [i for i in t.get_children() if ":" in i and not i.startswith(("section", "empty"))]

    def test_generic_mode_quick_scan(self):
        from cardiag.gui import app as app_mod
        self.start("lexus")          # no module data yet; same family as the simulator's VIN
        with patch("cardiag.quickscan.run_module_scan",
                   side_effect=AssertionError("module scan in generic mode")):
            self.scan()
        app = self.app
        self.assertEqual(app.session.state, qs.COMPLETE)
        self.assertEqual(self.rows(), ["obd:7E8", "obd:7E9"])
        self.assertIsNone(app.module_results)
        # a click selects a system; Enter System opens its codes, without a new scan
        app.systems_tree.selection_set("obd:7E8")
        self.root.update()
        self.assertEqual(app.nb.select(), str(app.vehicle_tab))
        self.assertEqual(app.selected_system, "obd:7E8")
        self.assertEqual(app.autoscan.topology.selected, "obd:7E8")
        app.enter_btn.invoke()                   # the unit's page, on Control units
        self.assertEqual(app.nb.select(), str(app.units_tab))
        self.assertEqual(app.open_unit, "obd:7E8")
        self.assertEqual(app.menu.active, "units")
        self.assertIsNotNone(app_mod)

    def test_toyota_quick_scan_and_open_a_module(self):
        self.start("toyota")
        self.scan()
        app = self.app
        self.assertEqual(app.session.state, qs.COMPLETE)
        engine = next(m for m in app.brand.modules if m.role == "engine")
        # the engine answers OBD2 and the module scan: one row, not two
        self.assertNotIn("obd:7E8", self.rows())
        self.assertIn(f"modules:{engine.uid:X}", self.rows())
        abs_uid = next(m.uid for m in app.brand.modules if m.role == "abs")
        with patch("cardiag.quickscan.run_module_scan",
                   side_effect=AssertionError("no rescan on click")):
            app.systems_tree.selection_set(f"modules:{abs_uid:X}")
            self.root.update()
            app.enter_system()
        self.assertEqual(app.open_unit, f"modules:{abs_uid:X}")
        self.assertEqual({d.code for d in app.autoscan.rows[app.open_unit].codes},
                         {"C1241", "C0200-1C", "U0100"})
        summary = app._summary()
        self.assertIn(str(summary.total()), app.autoscan.total_var.get())

    def test_stop_button(self):
        self.start("toyota")
        app = self.app
        app.quick_scan()
        self.wait(lambda: app.session.state == qs.SCANNING and "module" in app.session.detail)
        self.assertEqual(str(app.stop_btn["state"]), "normal")
        app.stop_scan()
        self.wait(lambda: not app.quick_running)
        self.assertEqual(app.session.state, qs.PARTIAL)
        self.assertEqual(app.session.detail,
                         app.tr("session.partial.cancelled", codes=app._summary().total()))
        self.assertIsNotNone(app.obd)                   # still connected

    def test_escape_stops_quick_scan_then_returns_to_step_two(self):
        self.start("toyota")
        app = self.app
        obd = app.obd
        app.quick_scan()
        self.wait(lambda: app.session.state == qs.SCANNING and "module" in app.session.detail)
        app._on_escape()
        self.assertTrue(app.back_after_quick)
        self.assertEqual(app.screen, "main")            # waits for the scan to stop
        self.wait(lambda: app.screen == "connect")
        self.assertEqual(app.session.state, qs.PARTIAL)
        self.assertGreater(app._summary().total(), 0)  # completed OBD reads are retained
        self.assertIs(app.obd, obd)                    # still connected on step 2
        app._on_escape()                               # step 2 -> brands, disconnects
        self.wait(lambda: app.screen == "home")
        self.assertIsNone(app.obd)

    def test_connection_lost(self):
        self.start("toyota")
        app = self.app
        mute_all(app.bus)
        self.scan()
        self.assertEqual(app.session.state, qs.FAILED)
        self.assertEqual(app.session.detail, app.tr("errors.codes_no_response"))
        self.assertEqual(app.session.next_key, "session.next.connection_lost")
        self.assertIsNone(app.obd)                      # cable released
        self.assertEqual(str(app.quick_btn["state"]), "disabled")

    def test_arabic_window(self):
        self.app.change_language("ar")
        self.start(None)                                # Generic OBD2
        self.scan()
        self.assertEqual(self.app.session.state, qs.COMPLETE)
        msg = self.app.session_msg.get()
        self.assertIn(Translator("ar")("session.state.complete"), msg)


if __name__ == "__main__":
    unittest.main()


class WarningLightTests(unittest.TestCase):
    """The check-engine light goes on the unit that reported it, and only
    when it is on (quickscan.build_summary)."""

    def rows(self, info):
        tr = Translator("en")
        summary = qs.build_summary(info, [], None, None, None, tr)
        return {r.target: r.mil_on for r in summary.rows}

    def test_light_on_marks_the_engine_unit(self):
        from cardiag.obd.pids import MonitorStatus
        ecus = [(0x7E8, None, "engine", 10), (0x7E9, None, "transmission", 4)]
        self.assertEqual(self.rows({"ecus": ecus, "mil": MonitorStatus(True, 2),
                                    "mil_ecu": 0x7E8}), {0x7E8: True, 0x7E9: False})
        # without the address, the unit with the engine role
        self.assertEqual(self.rows({"ecus": ecus, "mil": MonitorStatus(True, 1)}),
                         {0x7E8: True, 0x7E9: False})

    def test_light_off_or_unknown_marks_nothing(self):
        from cardiag.obd.pids import MonitorStatus
        ecus = [(0x7E8, None, "engine", 10)]
        self.assertEqual(self.rows({"ecus": ecus, "mil": MonitorStatus(False, 1),
                                    "mil_ecu": 0x7E8}), {0x7E8: False})
        self.assertEqual(self.rows({"ecus": ecus, "mil": None}), {0x7E8: False})
        self.assertEqual(self.rows({"ecus": ecus}), {0x7E8: False})

    def test_no_symbol_before_the_codes_are_read(self):
        from cardiag.obd.pids import MonitorStatus
        info = {"ecus": [(0x7E8, None, "engine", 10)], "mil": MonitorStatus(True, 2),
                "mil_ecu": 0x7E8}
        summary = qs.build_summary(info, None, None, None, None, Translator("en"))
        self.assertFalse(any(r.mil_on for r in summary.rows))


class FullNameTests(unittest.TestCase):
    """The Auto scan List shows each unit's long name with its short name."""

    def test_brand_modules_have_full_names_in_both_languages(self):
        brand = load_brand("toyota")
        for m in brand.modules:
            for lang in ("en", "ar"):
                full = m.full_name(lang)
                self.assertTrue(full.endswith(")"), (m.key, lang, full))
                self.assertNotEqual(full, m.name(lang), (m.key, lang))

    def test_obd2_units_without_brand_data(self):
        info = {"ecus": [(0x7E8, None, "engine", 10), (0x7E9, None, "transmission", 4),
                         (0x7EA, None, None, 1)]}
        for lang in ("en", "ar"):
            tr = Translator(lang)
            rows = {r.target: r for r in qs.build_summary(info, [], None, None, None, tr).rows}
            self.assertEqual(rows[0x7E8].full_name, tr("ecu.engine_full"))
            self.assertEqual(rows[0x7E9].full_name, tr("ecu.transmission_full"))
            self.assertEqual(rows[0x7EA].full_name, rows[0x7EA].name)   # no long name known
