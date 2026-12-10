"""The diagnostic report: details the technician types, the odometer (read
from the car and locked, or typed), the report content built from the Quick
Scan summary, the PDF in Arabic and English, and the details window.

All car data comes from the simulator; the VIN is the simulator's made-up one.
"""

import os
import tempfile
import time
import unittest
from datetime import datetime
from unittest.mock import patch

from cardiag import quickscan as qs
from cardiag.diag import load_brand
from cardiag.i18n import Translator
from cardiag.obd import ObdClient
from cardiag.obd.dtc import Dtc
from cardiag.report import SessionSnapshot, build_report, default_filename, write_pdf
from cardiag.report.details import (MAX_ODOMETER_KM, ODO_TECHNICIAN, ODO_VEHICLE,
                                    ReportDetails, clean, form_values, format_km,
                                    odometer_for_report, parse_odometer, phone_error, validate)
from cardiag.report.model import DASH, dtc_status
from cardiag.report.pdf import ReportError, find_fonts, visual_line
from cardiag.sim import SimulatedCanBus
from cardiag.presentation import ident_engine_text
from cardiag.vehicle_ident import SRC_LOCAL, VehicleIdent

SIM_VIN = "JTDBR32E720123456"          # the simulator's made-up VIN
NOW = datetime(2026, 12, 8, 10, 30)
DETAILS = ReportDetails(plate="TEST 1", customer_name="Test Customer",
                        customer_phone="+968 0000 0000", technician="Test Technician",
                        repair_order="RO-1", notes="Check wiring first.")


def identify(obd):
    from cardiag.gui.app import App
    return App._collect_info(obd)


def sim_scan(brand_key="toyota", odometer=True):
    """A Quick Scan on the simulator: (result, brand)."""
    bus = SimulatedCanBus()
    if not odometer:
        bus.engine.pids.pop(0xA6)
    try:
        obd = ObdClient(bus)
        obd.connect()
        brand = load_brand(brand_key) if brand_key else None
        return qs.run_quick_scan(obd, bus, brand, identify, None, None), brand
    finally:
        bus.shutdown()


SCANS = {}


def scan(brand_key="toyota", odometer=True):
    key = (brand_key, odometer)
    if key not in SCANS:
        SCANS[key] = sim_scan(brand_key, odometer)
    return SCANS[key]


def snapshot(lang="en", brand_key="toyota", odometer=True, details=DETAILS, **kw):
    result, brand = scan(brand_key, odometer)
    tr = Translator(lang)
    data = dict(brand_name="Toyota" if brand else None, vin=result.info.get("vin"),
                odometer=result.info.get("odometer"), details=details,
                interface="Simulator", protocol=result.info.get("protocol"),
                summary=qs.build_summary(result.info, result.dtcs, result.obd_error_key,
                                         result.modules, brand, tr),
                dtcs=result.dtcs, modules=result.modules, test_time=NOW)
    data.update(kw)
    return SessionSnapshot(**data)


def pairs(report):
    return {k: v for block in report.blocks for k, v in block.pairs}


class DetailsTests(unittest.TestCase):
    def test_parse_odometer(self):
        for text, value in (("123456", 123456.0), ("123,456", 123456.0), (" 98 765 ", 98765.0),
                            ("١٢٣٤٥", 12345.0), ("1500 km", 1500.0), ("1500KM", 1500.0),
                            ("0", 0.0), ("12.34", 12.3)):
            self.assertEqual(parse_odometer(text), (value, None), text)
        for text in ("", "   ", None):
            self.assertEqual(parse_odometer(text), (None, None))
        self.assertEqual(parse_odometer("abc"), (None, "report.err_odometer_number"))
        self.assertEqual(parse_odometer("-5"), (None, "report.err_odometer_range"))
        self.assertEqual(parse_odometer(str(MAX_ODOMETER_KM + 1)),
                         (None, "report.err_odometer_range"))

    def test_phone(self):
        for ok in ("", "+968 9123 4567", "24-123456", "99123456"):
            self.assertIsNone(phone_error(ok), ok)
        for bad in ("call me", "12a45", "+", "--1"):
            self.assertEqual(phone_error(bad), "report.err_phone", bad)

    def test_clean_trims_and_limits(self):
        self.assertEqual(clean("  A   12  ", "plate"), "A 12")
        self.assertEqual(len(clean("x" * 500, "customer_name")), 60)
        self.assertEqual(clean(" line one\nline two ", "notes"), "line one\nline two")

    def test_validate_typed_odometer(self):
        details, errors = validate({"odometer": "45,000", "plate": " B 7 "}, None)
        self.assertEqual(errors, {})
        self.assertEqual((details.odometer_typed, details.plate), (45000.0, "B 7"))
        self.assertEqual(details.customer_name, "")          # never guessed
        details, errors = validate({"odometer": "lots", "customer_phone": "x"}, None)
        self.assertIsNone(details)
        self.assertEqual(errors, {"odometer": "report.err_odometer_number",
                                  "customer_phone": "report.err_phone"})

    def test_validate_locked_odometer_ignores_the_field(self):
        details, errors = validate({"odometer": "not a number"}, 123456.7)
        self.assertEqual(errors, {})
        self.assertIsNone(details.odometer_typed)

    def test_odometer_source(self):
        typed = ReportDetails(odometer_typed=1000.0)
        self.assertEqual(odometer_for_report(123456.7, typed), (123456.7, ODO_VEHICLE))
        self.assertEqual(odometer_for_report(None, typed), (1000.0, ODO_TECHNICIAN))
        self.assertEqual(odometer_for_report(None, ReportDetails()), (None, None))

    def test_form_values(self):
        self.assertEqual(form_values(DETAILS, 123456.7)["odometer"], "123,457")
        self.assertEqual(form_values(ReportDetails(odometer_typed=5000.0), None)["odometer"],
                         "5,000")
        values = form_values(ReportDetails(), None)
        self.assertEqual(values["odometer"], "")
        self.assertEqual(values["plate"], "")
        self.assertEqual(format_km(999.5), "1,000")


class OdometerReadTests(unittest.TestCase):
    def setUp(self):
        self.bus = SimulatedCanBus()
        self.obd = ObdClient(self.bus)
        self.obd.connect()

    def tearDown(self):
        self.bus.shutdown()

    def test_read_from_the_car(self):
        self.obd.read_supported_pids()
        self.assertEqual(self.obd.read_odometer(), 123456.7)

    def test_car_without_pid_a6(self):
        self.bus.engine.pids.pop(0xA6)
        self.obd.read_supported_pids()
        self.assertIsNone(self.obd.read_odometer())

    def test_impossible_value_is_ignored(self):
        self.bus.engine.pids[0xA6] = lambda: b"\xFF\xFF\xFF\xFF"
        self.obd.read_supported_pids()
        self.assertIsNone(self.obd.read_odometer())

    def test_identify_reads_it(self):
        self.assertEqual(identify(self.obd)["odometer"], 123456.7)


class ReportModelTests(unittest.TestCase):
    def test_totals_match_the_scan_summary(self):
        for lang in ("en", "ar"):
            snap = snapshot(lang)
            r = build_report(snap, Translator(lang), False, now=NOW)
            summary = snap.summary
            self.assertGreater(summary.total(), 0)
            self.assertEqual(r.code_count, summary.total())
            self.assertEqual(r.system_count, len(summary.rows))
            faults = [row for row in summary.rows if row.result == qs.SYS_FAULTS]
            self.assertEqual([g.system for g in r.dtc_groups], [row.name for row in faults])
            for group, row in zip(r.dtc_groups, faults):
                self.assertEqual(len(group.rows), row.count, row.name)
            tr = Translator(lang)
            self.assertEqual(r.systems_title, tr("report.systems_title",
                                                 count=len(summary.rows)))
            self.assertEqual(r.dtc_title, tr("report.dtc_title", count=summary.total()))
            # each system line says what the Vehicle tab says
            lines = [s for s in r.systems if s.kind == "system"]
            self.assertEqual([(s.name, s.result, s.count) for s in lines],
                             [(row.name, row.result, row.count) for row in summary.rows])
            no_answer = next(s for s in lines if s.result == qs.SYS_NO_ANSWER)
            self.assertEqual(no_answer.text, tr("summary.result.no_answer"))

    def test_title_uses_the_chosen_brand(self):
        tr = Translator("en")
        r = build_report(snapshot(), tr, False, now=NOW)
        self.assertEqual(r.title, "Toyota Vehicle Diagnostic Report")
        r = build_report(snapshot(brand_key=None), tr, False, now=NOW)
        self.assertEqual(r.title, tr("report.title_generic"))
        self.assertFalse(any(row.section == "modules" for row in snapshot(brand_key=None)
                             .summary.rows))
        ar = Translator("ar")
        self.assertEqual(build_report(snapshot("ar", brand_name="تويوتا"), ar, False,
                                      now=NOW).title, ar("report.title_brand", brand="تويوتا"))

    def test_vehicle_information(self):
        tr = Translator("en")
        r = build_report(snapshot(), tr, True, now=NOW)
        info = pairs(r)
        self.assertEqual(info[tr("report.make")], "Toyota")
        self.assertEqual(info[tr("report.year")], "2002")
        self.assertEqual(info[tr("report.vin")], SIM_VIN)
        self.assertEqual(info[tr("report.plate")], "TEST 1")
        self.assertTrue(r.vin_included)
        self.assertEqual(r.running[0], "Toyota 2002")
        self.assertEqual(r.running[1], tr("report.running_time", time="2026-12-08 10:30"))
        self.assertEqual(r.running[2], tr("report.running_id", id="CD-20261208-103000"))
        self.assertEqual(r.report_id, "CD-20261208-103000")

    def test_model_and_engine_from_nhtsa(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            # without an NHTSA result: dashes
            info = pairs(build_report(snapshot(lang), tr, True, now=NOW))
            self.assertEqual(info[tr("report.model")], DASH)
            self.assertEqual(info[tr("report.engine")], DASH)
            ident = VehicleIdent(SIM_VIN, SRC_LOCAL, make="TOYOTA", model="Camry", year=2003,
                                 displacement_l="2.4", cylinders=4, engine_model="2AZ-FE")
            r = build_report(snapshot(lang, ident=ident), tr, False, now=NOW)
            info = pairs(r)
            self.assertEqual(info[tr("report.model")], "Camry")
            self.assertEqual(info[tr("report.engine")], ident_engine_text(ident, tr))
            for part in ("2.4L", tr("ident.cylinders", count=4), "2AZ-FE"):
                self.assertIn(part, info[tr("report.engine")])
            self.assertEqual(info[tr("report.year")], "2003")      # NHTSA's year wins
            self.assertEqual(r.running[0], "%s Camry 2003" % info[tr("report.make")])
        # a result for another VIN is not used
        other = VehicleIdent("4T1B11HK4JU000123", SRC_LOCAL, model="Camry", year=2018)
        info = pairs(build_report(snapshot(ident=other), Translator("en"), True, now=NOW))
        self.assertEqual(info["Model"], DASH)
        self.assertEqual(info["Year"], "2002")

    def test_vin_withheld_unless_asked(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            r = build_report(snapshot(lang), tr, include_vin=False, now=NOW)
            self.assertEqual(pairs(r)[tr("report.vin")], tr("report.vin_withheld"))
            self.assertFalse(r.vin_included)
            r = build_report(snapshot(lang, vin=None), tr, include_vin=True, now=NOW)
            self.assertEqual(pairs(r)[tr("report.vin")], tr("report.vin_unknown"))
            self.assertFalse(r.vin_included)

    def test_odometer_read_from_the_vehicle(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            # a typed value never replaces the car's reading
            snap = snapshot(lang, details=ReportDetails(odometer_typed=5.0))
            r = build_report(snap, tr, False, now=NOW)
            self.assertEqual(pairs(r)[tr("report.odometer")],
                             tr("report.odo_vehicle", km="123,457"))
        self.assertEqual(pairs(build_report(snapshot(), Translator("en"), False, now=NOW))
                         ["Odometer"], "123,457 km (read from vehicle)")

    def test_odometer_typed_by_the_technician(self):
        tr = Translator("en")
        snap = snapshot(odometer=False, details=ReportDetails(odometer_typed=98765.0))
        self.assertIsNone(snap.odometer)
        r = build_report(snap, tr, False, now=NOW)
        self.assertEqual(pairs(r)[tr("report.odometer")], "98,765 km (entered by technician)")
        r = build_report(snapshot(odometer=False, details=ReportDetails()), tr, False, now=NOW)
        self.assertEqual(pairs(r)[tr("report.odometer")], DASH)

    def test_optional_fields_are_never_guessed(self):
        tr = Translator("en")
        r = build_report(snapshot(details=ReportDetails()), tr, False, now=NOW)
        info = pairs(r)
        for key in ("plate", "customer_name", "customer_phone", "technician", "repair_order"):
            self.assertEqual(info[tr(f"report.{key}")], DASH, key)
        self.assertEqual(r.notes, "")
        self.assertEqual([v for _, v in r.sign_lines], ["", "", ""])
        r = build_report(snapshot(), tr, False, now=NOW)
        self.assertEqual([v for _, v in r.sign_lines], ["Test Customer", "Test Technician", ""])
        self.assertEqual(pairs(r)[tr("report.repair_order")], "RO-1")

    def test_dtc_status(self):
        tr = Translator("en")
        self.assertEqual(dtc_status("Stored", True, tr), "Active")
        self.assertEqual(dtc_status("Stored", False, tr), "Stored")
        self.assertEqual(dtc_status("Permanent", True, tr), "Permanent")
        self.assertEqual(dtc_status("History", True, tr), "History")
        r = build_report(snapshot(), tr, False, now=NOW)
        statuses = {row.status for g in r.dtc_groups for row in g.rows}
        self.assertTrue({"Active", "Stored", "Pending", "Permanent", "History"} <= statuses)
        # OBD2 codes have no "failing now" bit, so they are never marked Active
        dtcs = [Dtc("P0301", "Stored", 0x7E8), Dtc("P0420", "Pending", 0x7E8)]
        summary = qs.build_summary({"ecus": [(0x7E8, "ECM", "engine", None)]}, dtcs, None,
                                   None, None, tr)
        obd_only = build_report(SessionSnapshot(summary=summary, dtcs=dtcs), tr, False, now=NOW)
        self.assertTrue(obd_only.dtc_groups)
        self.assertNotIn("Active", {row.status for g in obd_only.dtc_groups for row in g.rows})

    def test_duplicate_codes_are_counted_once(self):
        tr = Translator("en")
        dtcs = [Dtc("P0301", "Stored", 0x7E8), Dtc("P0301", "Stored", 0x7E8),
                Dtc("P0301", "Pending", 0x7E8)]
        info = {"ecus": [(0x7E8, "ECM", "engine", None)]}
        summary = qs.build_summary(info, dtcs, None, None, None, tr)
        r = build_report(SessionSnapshot(summary=summary, dtcs=dtcs), tr, False, now=NOW)
        self.assertEqual(r.code_count, summary.total())
        self.assertEqual([row.status for row in r.dtc_groups[0].rows], ["Stored", "Pending"])

    def test_nothing_read(self):
        tr = Translator("en")
        r = build_report(SessionSnapshot(), tr, False, now=NOW)
        self.assertEqual(r.systems, [])
        self.assertEqual(r.systems_note, tr("report.systems_none"))
        self.assertEqual(r.dtc_note, tr("report.codes_not_read"))
        self.assertEqual(r.code_count, 0)

    def test_arabic(self):
        tr = Translator("ar")
        r = build_report(snapshot("ar"), tr, False, now=NOW)
        self.assertTrue(r.rtl)
        self.assertEqual(r.page_label.format(page=1, total=3), "صفحة 1 من 3")
        self.assertEqual(r.blocks[0].title, tr("report.vehicle_info"))

    def test_default_filename(self):
        self.assertEqual(default_filename(NOW), "CarDiag_report_20261208_1030.pdf")


class PdfTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, report, name="r"):
        path = os.path.join(self.tmp.name, f"{name}.pdf")
        drawn = write_pdf(report, path)
        with open(path, "rb") as f:
            self.assertEqual(f.read(5), b"%PDF-")
        self.assertFalse(os.path.exists(path + ".tmp"))
        return drawn

    def test_running_line_and_page_numbers_on_every_page(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            r = build_report(snapshot(lang), tr, False, now=NOW)
            drawn = self.write(r, lang)
            pages = [t for t in drawn if t.startswith(tr("report.page_of", page="", total="")
                                                      .split(" ")[0])]
            total = len(pages)
            self.assertGreaterEqual(total, 2, lang)
            self.assertEqual(pages, [r.page_label.format(page=n, total=total)
                                     for n in range(1, total + 1)])
            for text in r.running:
                self.assertEqual(drawn.count(text), total, text)

    def test_sections_in_order(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            r = build_report(snapshot(lang), tr, True, now=NOW)
            drawn = self.write(r, lang)
            order = [r.title, tr("report.vehicle_info"), tr("report.customer_info"),
                     tr("report.device_info"), r.systems_title, r.dtc_title,
                     r.dtc_groups[0].title, tr("report.notes_title"), r.keep_note]
            positions = [drawn.index(t) for t in order]
            self.assertEqual(positions, sorted(positions), lang)
            text = " ".join(drawn)
            for code in ("P0301", "C1241", "B2799"):
                self.assertIn(code, text)
            self.assertIn(SIM_VIN, text)
            self.assertIn(tr("report.odo_vehicle", km="123,457"), text)

    def test_vin_left_out(self):
        tr = Translator("ar")
        text = " ".join(self.write(build_report(snapshot("ar"), tr, False, now=NOW)))
        self.assertNotIn(SIM_VIN, text)
        self.assertIn(tr("report.vin_withheld"), text)

    def test_empty_report(self):
        drawn = self.write(build_report(SessionSnapshot(), Translator("en"), False, now=NOW))
        self.assertIn(Translator("en")("report.systems_none"), drawn)

    def test_missing_arabic_font_raises_translatable_error(self):
        with tempfile.TemporaryDirectory() as empty:
            with patch.dict(os.environ, {"CARDIAG_FONT_DIR": empty, "WINDIR": empty}):
                with self.assertRaises(ReportError) as caught:
                    find_fonts()
        self.assertEqual(caught.exception.key, "font_unavailable")


class VisualLineTests(unittest.TestCase):
    def test_latin_text_untouched_even_in_arabic_report(self):
        for s in ("ECM EngineControl [7E8]", "-1.6", "2026-12-03 14:05", ""):
            self.assertEqual(visual_line(s, rtl=True), s)

    def test_arabic_is_joined_and_reversed(self):
        out = visual_line("رمز", rtl=True)
        self.assertNotEqual(out, "رمز")              # reshaped to joined letter forms
        self.assertTrue(all("ﭐ" <= ch <= "﻿" for ch in out))

    def test_numbers_keep_their_order_inside_arabic(self):
        out = visual_line("الإصدار CarDiag 0.1.0", rtl=True)
        self.assertIn("CarDiag 0.1.0", out)
        self.assertTrue(out.startswith("CarDiag 0.1.0"))


class WindowTestBase(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"no display: {e}")
        self.root.withdraw()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass


class ReportFormTests(WindowTestBase):
    def form(self, details=ReportDetails(), car_odometer=None, lang="en"):
        from cardiag.gui.report_form import ReportForm
        return ReportForm(self.root, Translator(lang), details, car_odometer)

    def test_odometer_locked_when_the_car_gives_it(self):
        for lang in ("en", "ar"):
            f = self.form(car_odometer=123456.7, lang=lang)
            self.assertTrue(f.odometer_locked)
            self.assertEqual(f.vars["odometer"].get(), "123,457")
            self.assertIn(Translator(lang)("report.form_odo_locked").split(" ")[0],
                          f.odo_hint.cget("text"))
            f.vars["plate"].set("  A 1 ")
            f.submit()
            self.assertEqual(f.result.plate, "A 1")
            self.assertIsNone(f.result.odometer_typed)

    def test_odometer_typed_when_the_car_does_not_give_it(self):
        f = self.form()
        self.assertFalse(f.odometer_locked)
        self.assertEqual(f.vars["odometer"].get(), "")
        f.vars["odometer"].set("lots")
        f.submit()
        self.assertIsNone(f.result)
        self.assertTrue(f.winfo_exists())                    # stays open to fix it
        self.assertEqual(" ".join(f.errors["odometer"].cget("text").split()),
                         Translator("en")("report.err_odometer_number"))
        f.vars["odometer"].set("87,000")
        f.notes.insert("end", "Customer reports a rough idle.")
        f.submit()
        self.assertEqual(f.result.odometer_typed, 87000.0)
        self.assertEqual(f.result.notes, "Customer reports a rough idle.")

    def test_remembered_values_are_shown_again(self):
        f = self.form(DETAILS)
        self.assertEqual(f.vars["customer_name"].get(), "Test Customer")
        self.assertEqual(f.notes.get("1.0", "end-1c"), "Check wiring first.")
        f.cancel()
        self.assertIsNone(f.result)


class SaveReportWindowTests(WindowTestBase):
    """The whole Save Report path in the real (hidden) window, on the simulator."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"CARDIAG_SETTINGS_DIR": self.tmp.name})
        self.env.start()
        from cardiag.brand_index import find_brand
        from cardiag.gui import app as app_mod
        self.app_mod = app_mod
        offline = patch.object(app_mod.App, "internet_check", staticmethod(lambda: False))
        offline.start()
        self.addCleanup(offline.stop)
        with patch.object(app_mod, "list_devices", return_value=[]):
            self.app = app_mod.App(self.root, {"language": "en"})
        app = self.app
        app.choose_brand(find_brand(app.brand_entries, "toyota"))
        app.connect()
        self.wait(lambda: app.session.state == qs.CONNECTED)
        app.read_vin()                                 # Connect does not read it
        self.wait(lambda: not app.vin_reading)
        with patch.object(app, "quick_scan"):
            app.continue_to_main()
        app.quick_scan()
        self.wait(lambda: not app.quick_running and not app.session.busy)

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
                self.fail("timed out")
            self.root.update()
            time.sleep(0.02)

    def test_save_report(self):
        app, mod = self.app, self.app_mod
        self.assertEqual(app.info.get("odometer"), 123456.7)
        self.assertIsNotNone(app.scan_time)
        path = os.path.join(self.tmp.name, "out.pdf")
        seen = {}

        def details(parent, tr, current, car_odometer):
            seen["odometer"] = car_odometer
            return DETAILS
        written = {}
        real_write = mod.write_pdf

        def write(report, p):
            written["report"] = report
            return real_write(report, p)
        with patch.object(mod, "ask_details", side_effect=details), \
                patch.object(mod.dialogs, "ask", return_value="exclude"), \
                patch.object(mod.dialogs, "ask_yes_no", return_value=False), \
                patch.object(mod.filedialog, "asksaveasfilename", return_value=path), \
                patch.object(mod, "write_pdf", side_effect=write):
            app.save_report()
        self.assertTrue(os.path.exists(path))
        self.assertEqual(seen["odometer"], 123456.7)
        r = written["report"]
        summary = app._summary()
        self.assertEqual(r.code_count, summary.total())
        self.assertEqual(r.system_count, len(summary.rows))
        self.assertEqual(r.title, "Toyota Vehicle Diagnostic Report")
        self.assertFalse(r.vin_included)
        self.assertEqual(app.report_details, DETAILS)        # remembered for the session

        # cancelling the form saves nothing and keeps the remembered details
        with patch.object(mod, "ask_details", return_value=None), \
                patch.object(mod.filedialog, "asksaveasfilename") as save_as:
            app.save_report()
        save_as.assert_not_called()
        self.assertEqual(app.report_details, DETAILS)

        # back to the brand screen forgets them (the next car is another customer)
        app.go_connect()
        self.wait(lambda: app.screen == "connect")
        app.go_home()
        self.wait(lambda: app.screen == "home")
        self.assertEqual(app.report_details, ReportDetails())
        self.assertIsNone(app.scan_time)


if __name__ == "__main__":
    unittest.main()
