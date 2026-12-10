"""Grouping of fault codes, descriptions, value formatting, graph helpers."""

import unittest
from unittest.mock import patch

from cardiag.i18n import Translator
from cardiag.obd import dtc as dtc_mod
from cardiag.obd.dtc import Dtc
from cardiag.obd.pids import MonitorStatus
from cardiag.presentation import (SeriesBuffer, battery_no_power, battery_text, clear_explanation, codes_summary,
                                  dtc_description, format_value, group_dtcs, mil_text,
                                  module_label, nice_ticks)

EN, AR = Translator("en"), Translator("ar")


def label(ecu_id):
    return f"M{ecu_id:X}"


class GroupingTests(unittest.TestCase):
    DTCS = [Dtc("P0301", "Stored", 0x7E8), Dtc("P0171", "Stored", 0x7E8),
            Dtc("P0715", "Stored", 0x7E9), Dtc("P0420", "Pending", 0x7E8),
            Dtc("P0301", "Permanent", 0x7E8), Dtc("P0301", "Stored", 0x7E8)]  # last is a duplicate

    def test_groups_by_type_then_module(self):
        groups = group_dtcs(self.DTCS, EN, label)
        self.assertEqual([g.kind for g in groups], ["Stored", "Pending", "Permanent"])
        stored = groups[0]
        self.assertEqual([m.label for m in stored.modules], ["M7E8", "M7E9"])
        self.assertEqual([c.code for c in stored.modules[0].codes], ["P0171", "P0301"])
        self.assertEqual(stored.count, 3)
        self.assertEqual(stored.title, "Stored codes (3)")

    def test_empty_types_still_listed(self):
        groups = group_dtcs([Dtc("P0420", "Pending", 0x7E8)], EN, label)
        self.assertEqual([g.count for g in groups], [0, 1, 0])

    def test_summary(self):
        self.assertEqual(codes_summary(self.DTCS, EN), "3 stored, 1 pending, 1 permanent")
        self.assertEqual(codes_summary([], EN), EN("codes.none_found"))

    def test_descriptions_in_selected_language(self):
        groups = group_dtcs(self.DTCS, AR, label)
        row = groups[0].modules[0].codes[1]
        self.assertEqual(row.status, dtc_mod.KNOWN)
        self.assertEqual(row.description, dtc_mod.descriptions("ar")["P0301"])


class DescriptionFallbackTests(unittest.TestCase):
    def test_known(self):
        text, status = dtc_description("P0301", EN)
        self.assertEqual(status, dtc_mod.KNOWN)
        self.assertIn("misfire", text.lower())

    def test_manufacturer_code_says_so(self):
        text, status = dtc_description("P1234", AR)
        self.assertEqual(status, dtc_mod.MANUFACTURER)
        self.assertEqual(text, AR("codes.desc_manufacturer"))
        self.assertTrue(text.strip())

    def test_unknown_generic_code_says_so(self):
        self.assertNotIn("P2999", dtc_mod.descriptions("en"))   # not in any data file
        text, status = dtc_description("P2999", EN)
        self.assertEqual(status, dtc_mod.UNKNOWN)
        self.assertEqual(text, EN("codes.desc_unknown"))

    def test_english_only_is_marked(self):
        en_table = {"P0001": "Fuel volume regulator control circuit"}

        def fake(lang="en"):
            return en_table if lang == "en" else {}
        with patch.object(dtc_mod, "descriptions", fake):
            text, status = dtc_description("P0001", AR)
        self.assertEqual(status, dtc_mod.ENGLISH_ONLY)
        self.assertIn("Fuel volume regulator", text)
        self.assertNotEqual(text, en_table["P0001"])   # carries an Arabic note

    def test_arabic_table_has_no_extra_codes(self):
        self.assertEqual(set(dtc_mod.descriptions("ar")) - set(dtc_mod.descriptions("en")), set())

    def test_old_english_describe_still_works(self):
        self.assertIn("Manufacturer", dtc_mod.describe("P1234"))


class FormattingTests(unittest.TestCase):
    def test_format_value(self):
        self.assertEqual(format_value(850), "850")
        self.assertEqual(format_value(850.0), "850")
        self.assertEqual(format_value(14.1300), "14.13")
        self.assertEqual(format_value(-1.6), "-1.6")
        self.assertEqual(format_value(-0.0001), "0")
        self.assertEqual(format_value(0.125), "0.125")
        self.assertEqual(format_value(float("nan")), "--")
        self.assertEqual(format_value("Closed loop"), "Closed loop")

    def test_module_label(self):
        self.assertEqual(module_label(0x7E8, "ECM EngineControl", "engine", EN),
                         "ECM EngineControl [7E8]")
        self.assertEqual(module_label(0x7E9, None, "transmission", EN),
                         f"{EN('ecu.transmission')} [7E9]")

    def test_odometer_text(self):
        from cardiag.presentation import odometer_text
        self.assertEqual(odometer_text(123456.7, EN), "ODO: 123,457 km")
        self.assertEqual(odometer_text(None, EN), "ODO: --")
        self.assertEqual(odometer_text(0, AR), AR("bar.odo", value="0 " + AR("unit.km")))

    def test_mil_and_battery(self):
        self.assertIn("2", mil_text(MonitorStatus(True, 2), EN))
        self.assertNotEqual(mil_text(MonitorStatus(False, 0), AR), mil_text(MonitorStatus(True, 0), AR))
        self.assertEqual(battery_text(None, EN), "--")
        self.assertTrue(battery_text(12.4, EN).startswith("12.40"))
        self.assertEqual(battery_text(0.0, EN), "0.00 V")

    def test_battery_no_power(self):
        self.assertTrue(battery_no_power(0.0))
        self.assertTrue(battery_no_power(-0.01))
        for volts in (None, 0.01, 12.4, float("nan"), "x"):
            self.assertFalse(battery_no_power(volts), volts)

    def test_clear_explanation_mentions_everything(self):
        for tr in (EN, AR):
            parts = clear_explanation(tr)
            texts = [t for _, t in parts]
            for key in ("clear.erased_codes", "clear.erased_freeze", "clear.erased_readiness",
                        "clear.stays_permanent"):
                self.assertIn(tr(key), texts)
        en_text = " ".join(t for _, t in clear_explanation(EN)).lower()
        for word in ("freeze frame", "readiness", "permanent"):
            self.assertIn(word, en_text)


class GraphHelperTests(unittest.TestCase):
    def test_series_buffer_drops_old_points_and_text(self):
        buf = SeriesBuffer(window_s=10)
        buf.add(0.0, 1)
        buf.add(5.0, "Closed loop")     # not a number: ignored
        buf.add(11.0, 3)
        self.assertEqual([v for _, v in buf.points], [3])
        self.assertEqual(buf.value_range(), (3, 3))
        buf.clear()
        self.assertIsNone(buf.value_range())

    def test_nice_ticks(self):
        ticks = nice_ticks(646, 908)
        self.assertLessEqual(ticks[0], 646)
        self.assertGreaterEqual(ticks[-1], 908)
        self.assertEqual(ticks, sorted(ticks))
        self.assertGreaterEqual(len(nice_ticks(5, 5)), 2)
        self.assertEqual(nice_ticks(10, 0)[0] <= 0, True)


if __name__ == "__main__":
    unittest.main()


class AutoScanListTextTests(unittest.TestCase):
    """Texts of the Auto scan List, the footer and the header path."""

    def row(self, result="faults", count=2, codes=()):
        from cardiag.quickscan import SystemRow
        return SystemRow("obd", 0x7E8, "Engine (ECM)", "7E8", result, count, codes=list(codes))

    def test_status(self):
        from cardiag.presentation import unit_list_status
        self.assertEqual(unit_list_status(self.row(), EN), "Fault | 2")
        self.assertEqual(unit_list_status(self.row("ok", 0), EN), EN("summary.result.ok"))
        self.assertEqual(unit_list_status(self.row("no_answer", None), AR),
                         AR("summary.result.no_answer"))

    def test_codes_in_type_order_then_by_code(self):
        from cardiag.obd.dtc import Dtc
        from cardiag.presentation import unit_list_codes
        codes = [Dtc("P0420", "Pending", 0x7E8), Dtc("P0301", "Stored", 0x7E8),
                 Dtc("P0171", "Stored", 0x7E8), Dtc("P0301", "Permanent", 0x7E8),
                 Dtc("P0301", "Stored", 0x7E8)]
        rows = unit_list_codes(self.row(codes=codes), EN)
        self.assertEqual([(c, k) for c, _, k in rows],
                         [("P0171", "Stored"), ("P0301", "Stored"), ("P0420", "Pending"),
                          ("P0301", "Permanent")])
        self.assertTrue(all(desc for _, desc, _ in rows))

    def test_gearbox(self):
        from cardiag.presentation import gearbox_text
        self.assertEqual(gearbox_text("Automatic", EN), "Automatic")
        self.assertEqual(gearbox_text("Manual/Standard", EN), "Manual")
        self.assertEqual(gearbox_text("Continuously Variable Transmission (CVT)", EN), "CVT")
        self.assertEqual(gearbox_text("Dual-Clutch Transmission (DCT)", EN), "Dual clutch")
        self.assertIsNone(gearbox_text(None, EN))
        self.assertEqual(gearbox_text("Automatic", AR), AR("gearbox.automatic"))

    def test_footer_info_and_path(self):
        from cardiag.presentation import car_info_text, path_text
        from cardiag.vehicle_ident import VehicleIdent
        ident = VehicleIdent("X" * 17, "local", model="Camry", year=2018,
                             displacement_l="2.5", cylinders=4, transmission="Automatic")
        text = car_info_text("Toyota", ident, 2018, EN)
        self.assertTrue(text.startswith("Toyota / Camry / 2.5L"), text)
        self.assertTrue(text.endswith(" / 2018 / Automatic"), text)
        self.assertEqual(car_info_text("Toyota", None, 2002, EN), "Toyota / 2002")
        self.assertEqual(car_info_text(None, None, None, EN), "-")
        self.assertEqual(path_text(["Toyota", "", "Auto scan"]), "Toyota > Auto scan")
        self.assertEqual(path_text(["a", "b"], rtl=True), "a \u2190 b")
