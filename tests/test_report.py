"""Session report: content, VIN privacy and the PDF file (Arabic and English)."""

import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from cardiag.i18n import Translator
from cardiag.obd.dtc import Dtc
from cardiag.obd.pids import MonitorStatus
from cardiag.report import SessionSnapshot, build_report, default_filename, write_pdf
from cardiag.report.pdf import ReportError, find_fonts, visual_line

VIN = "JTDBR32E720123456"
NOW = datetime(2026, 12, 3, 14, 5)


def snapshot(**kw):
    data = dict(vin=VIN, battery=12.41, protocol="CAN 11-bit 500 kbit/s", interface="Simulator",
                mil=MonitorStatus(True, 2), module_labels={0x7E8: "ECM EngineControl [7E8]"},
                dtcs=[Dtc("P0301", "Stored", 0x7E8), Dtc("P1234", "Pending", 0x7E8)],
                live={0x0C: 850.0, 0x05: 72, 0x06: -1.6}, live_time=NOW)
    data.update(kw)
    return SessionSnapshot(**data)


class ReportModelTests(unittest.TestCase):
    def test_zero_battery_voltage_is_included_in_report(self):
        tr = Translator("en")
        r = build_report(snapshot(battery=0.0), tr, include_vin=False, now=NOW)
        self.assertIn("0.00", r.fields[1][1])

    def test_zero_battery_voltage_adds_warning(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            r = build_report(snapshot(battery=0.0), tr, include_vin=False, now=NOW)
            self.assertEqual(r.battery_warning, tr("report.battery_no_power", voltage="0.00"))
        self.assertIn("no power", build_report(snapshot(battery=0.0), Translator("en"), False,
                                               now=NOW).battery_warning)
        for volts in (12.41, None):
            r = build_report(snapshot(battery=volts), Translator("en"), False, now=NOW)
            self.assertIsNone(r.battery_warning)

    def test_vin_withheld_unless_asked(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            r = build_report(snapshot(), tr, include_vin=False, now=NOW)
            self.assertEqual(r.fields[0][1], tr("report.vin_withheld"))
            self.assertFalse(r.vin_included)
            r = build_report(snapshot(), tr, include_vin=True, now=NOW)
            self.assertEqual(r.fields[0][1], VIN)
            self.assertTrue(r.vin_included)

    def test_contents(self):
        tr = Translator("en")
        r = build_report(snapshot(), tr, include_vin=True, now=NOW)
        self.assertEqual(r.date_text, "2026-12-03 14:05")
        self.assertIn("12.41", r.fields[1][1])
        self.assertEqual([g.kind for g in r.code_groups], ["Stored", "Pending"])   # empty types left out
        self.assertEqual(r.code_groups[1].modules[0].codes[0].description,
                         tr("codes.desc_manufacturer"))
        values = {row[0]: row[1:] for row in r.live_rows}
        self.assertEqual(values[tr("pid.0C")], ("850", tr("unit.rpm")))
        self.assertEqual(values[tr("pid.06")][0], "-1.6")
        self.assertFalse(r.rtl)
        self.assertTrue(build_report(snapshot(), Translator("ar"), False).rtl)

    def test_nothing_read_yet(self):
        tr = Translator("en")
        r = build_report(snapshot(dtcs=None, live=None, vin=None, battery=None, mil=None), tr,
                         include_vin=True, now=NOW)
        self.assertEqual(r.codes_note, tr("report.codes_not_read"))
        self.assertEqual(r.live_note, tr("report.no_live"))
        self.assertEqual(r.fields[0][1], tr("report.vin_unknown"))
        r = build_report(snapshot(dtcs=[]), tr, include_vin=False, now=NOW)
        self.assertEqual(r.codes_note, tr("report.no_codes"))

    def test_default_filename(self):
        self.assertEqual(default_filename(NOW), "CarDiag_report_20261203_1405.pdf")


class PdfTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, lang, include_vin):
        path = os.path.join(self.tmp.name, f"r_{lang}.pdf")
        drawn = write_pdf(build_report(snapshot(), Translator(lang), include_vin, now=NOW), path)
        with open(path, "rb") as f:
            self.assertEqual(f.read(5), b"%PDF-")
        self.assertFalse(os.path.exists(path + ".tmp"))
        return " ".join(drawn)

    def test_arabic_pdf_without_vin(self):
        text = self.write("ar", include_vin=False)
        self.assertNotIn(VIN, text)
        self.assertIn("P0301", text)
        self.assertIn(Translator("ar")("report.vin_withheld"), text)

    def test_english_pdf_with_vin(self):
        text = self.write("en", include_vin=True)
        self.assertIn(VIN, text)
        self.assertIn("Cylinder 1 misfire", text)

    def test_zero_battery_warning_is_drawn_in_pdf(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            path = os.path.join(self.tmp.name, f"zero_{lang}.pdf")
            drawn = " ".join(write_pdf(build_report(snapshot(battery=0.0), tr, False, now=NOW),
                                       path))
            self.assertIn("OBD", drawn)          # only the warning line mentions OBD
            self.assertIn("0.00", drawn)
            if lang == "en":
                self.assertIn("Warning: the interface read 0.00 V", drawn)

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


if __name__ == "__main__":
    unittest.main()
