"""Settings: the stored values, the unit conversions, and the Settings window
(the gear button) on the simulator."""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

try:
    from tests import test_autoscan as base         # run from the repository folder
except ImportError:
    import test_autoscan as base                    # discover -s tests
from cardiag.i18n import Translator
from cardiag.obd import PIDS
from cardiag.presentation import convert_value, odometer_text, shown_unit
from cardiag.settings import DEFAULTS, font_factor, load_settings, save_settings

EN = Translator("en")
MILES = {"distance": "mi", "temperature": "F", "pressure": "psi"}


class StoredSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"CARDIAG_SETTINGS_DIR": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_defaults_and_round_trip(self):
        self.assertEqual(load_settings(), DEFAULTS)
        data = dict(DEFAULTS, font_size="large", distance="mi", search_lang="ar")
        save_settings(data)
        self.assertEqual(load_settings(), data)
        self.assertEqual(font_factor(data), 1.15)

    def test_unknown_values_fall_back(self):
        path = os.path.join(self.tmp.name, "settings.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"language": "xx", "font_size": "huge", "distance": "furlong",
                       "temperature": 7, "pressure": None, "search_lang": "fr",
                       "report_dir": "C:\\Reports"}, f)
        data = load_settings()
        for key in ("language", "font_size", "distance", "temperature", "pressure",
                    "search_lang"):
            self.assertEqual(data[key], DEFAULTS[key], key)
        self.assertEqual(data["report_dir"], "C:\\Reports")       # kept as it is


class UnitConversionTests(unittest.TestCase):
    def test_metric_stays_as_the_car_reports_it(self):
        for unit, value in (("km", 100), ("km/h", 50), ("°C", 90), ("kPa", 101)):
            self.assertEqual(convert_value(value, unit, DEFAULTS), value)
            self.assertEqual(shown_unit(unit, DEFAULTS), unit)

    def test_imperial(self):
        self.assertAlmostEqual(convert_value(100, "km", MILES), 62.1371)
        self.assertAlmostEqual(convert_value(100, "km/h", MILES), 62.1371)
        self.assertAlmostEqual(convert_value(90, "°C", MILES), 194.0)
        self.assertAlmostEqual(convert_value(-40, "°C", MILES), -40.0)
        self.assertAlmostEqual(convert_value(100, "kPa", MILES), 14.5038)
        self.assertEqual([shown_unit(u, MILES) for u in ("km", "km/h", "°C", "kPa")],
                         ["mi", "mph", "°F", "psi"])
        # each choice is its own: miles with °C and kPa
        self.assertEqual(convert_value(90, "°C", {"distance": "mi"}), 90)
        # other units, text values and missing values are left alone
        self.assertEqual(convert_value(3000, "rpm", MILES), 3000)
        self.assertEqual(convert_value("Closed loop", "", MILES), "Closed loop")
        self.assertIsNone(convert_value(None, "°C", MILES))
        self.assertEqual(shown_unit("%", MILES), "%")

    def test_odometer(self):
        self.assertEqual(odometer_text(100000, EN), EN("bar.odo", value="100,000 km"))
        self.assertEqual(odometer_text(100000, EN, MILES), EN("bar.odo", value="62,137 mi"))
        self.assertEqual(odometer_text(None, EN, MILES), EN("bar.odo", value="--"))

    def test_every_pid_unit_has_a_text(self):
        for unit in {p.unit for p in PIDS.values()} | {"mi", "mph", "°F", "psi"}:
            if unit:
                for lang in ("en", "ar"):
                    self.assertNotEqual(Translator(lang)(f"unit.{unit}"), f"unit.{unit}",
                                        (lang, unit))


class SettingsWindowTests(base.AutoScanWindowTests):
    """The gear button and the Settings window, on the real (hidden) window."""

    # the inherited window tests run in test_autoscan already
    for name in [n for n in dir(base.AutoScanWindowTests) if n.startswith("test_")]:
        locals()[name] = None
    del name

    def test_gear_on_every_screen_and_no_language_box(self):
        from cardiag.brand_index import find_brand
        from cardiag.gui import app as app_mod
        with patch.object(app_mod.App, "internet_check", staticmethod(lambda: False)), \
                patch.object(app_mod, "list_devices", return_value=[]):
            self.app = app = app_mod.App(self.root, {"language": "en"})
            self.assertTrue(app.settings_btn.winfo_exists())            # brand screen
            self.assertFalse(hasattr(app, "lang_combo"))
            app.choose_brand(find_brand(app.brand_entries, "toyota"))
            self.assertTrue(app.settings_btn.winfo_exists())            # step 2
            self.assertEqual(app.settings_btn.cget("text"), app.T("settings.open"))

    def test_language_and_text_size(self):
        app = self.open()
        base_scaling = app.base_scaling
        app.settings_btn.invoke()
        self.root.update()
        dialog = app.settings_dialog
        self.assertEqual(dialog.vars["language"].get(), "en")
        self.assertEqual(dialog.vars["font_size"].get(), "normal")
        dialog.vars["language"].set("ar")
        dialog.vars["font_size"].set("large")
        dialog.save()
        self.root.update()
        self.assertFalse(dialog.winfo_exists())
        self.assertEqual(app.tr.lang, "ar")
        self.assertAlmostEqual(float(self.root.tk.call("tk", "scaling")), base_scaling * 1.15,
                               places=2)          # Tk rounds it a little
        self.assertEqual(app.status_var.get(), app.U(app.tr("settings.saved")))
        # stored for next time; the scan results and the page stay
        stored = load_settings()
        self.assertEqual((stored["language"], stored["font_size"]), ("ar", "large"))
        self.assertTrue(app.scanned)
        self.assertEqual(app.screen, "main")
        # the old language box is gone; the gear is in the header
        self.assertFalse(hasattr(app, "lang_combo"))
        self.assertTrue(app.settings_btn.winfo_ismapped() or app.settings_btn.winfo_manager())
        # Cancel changes nothing
        app.open_settings()
        self.root.update()
        app.settings_dialog.vars["font_size"].set("small")
        app.settings_dialog.cancel_btn.invoke()
        self.root.update()
        self.assertEqual(app.settings["font_size"], "large")

    def test_units(self):
        app = self.open()
        app.info["odometer"] = 100000
        app.status_icons.odometer = 100000
        app.open_settings()
        self.root.update()
        for key, value in MILES.items():
            app.settings_dialog.vars[key].set(value)
        app.settings_dialog.save()
        self.root.update()
        self.assertIn("62,137", app.status_icons.odo.cget("text"))
        self.assertIn(app.tr("unit.mi"), app.status_icons.odo.cget("text"))
        coolant = 0x05
        self.assertEqual(app._unit_text(coolant), "°F")
        # live data arrives converted: value, minimum and maximum
        engine = next(r for r in app._summary().rows if r.obd_ecu is not None)
        app.open_unit_page(engine.key, "live")
        self.root.update()
        app.pid_tree.selection_set(str(coolant))
        app.start_live()
        self.wait(lambda: coolant in app.live_values)
        app.stop_live()
        self.wait(lambda: not app.live_running)
        celsius = app.obd.read_pids([coolant], ecu=engine.obd_ecu)[coolant]
        self.assertAlmostEqual(app.live_values[coolant], celsius * 9 / 5 + 32, delta=5)
        self.assertGreater(app.live_values[coolant], 100)          # °F, not °C

    def test_search_language_and_report_folder(self):
        app = self.open()
        app.open_settings()
        self.root.update()
        dialog = app.settings_dialog
        dialog.vars["search_lang"].set("ar")
        with patch("cardiag.gui.settings_dialog.filedialog.askdirectory",
                   return_value=self.tmp.name):
            dialog.dir_button.invoke()
        dialog.save()
        self.root.update()
        self.assertEqual(load_settings()["search_lang"], "ar")
        self.assertEqual(load_settings()["report_dir"], os.path.normpath(self.tmp.name))
        row = next(r for r in app._summary().rows if r.codes)
        app.open_unit_page(row.key, "codes")
        self.root.update()
        app.units_page.codes_tree.selection_set("c0")
        self.root.update()
        with patch("cardiag.gui.app.webbrowser.open") as browser:
            app.google_btn.invoke()
        self.assertIn("hl=ar", browser.call_args.args[0])

    def test_bad_interval_and_busy(self):
        app = self.open()
        app.open_settings()
        self.root.update()
        dialog = app.settings_dialog
        dialog.vars["live_interval"].set("9")
        dialog.save()
        self.root.update()
        self.assertTrue(dialog.winfo_exists())                     # stays open, says why
        self.assertTrue(dialog.error_var.get())
        dialog.vars["live_interval"].set("1.5")
        dialog.save()
        self.root.update()
        self.assertEqual(app.live_interval_var.get(), "1.5")
        self.assertEqual(load_settings()["live_interval"], "1.5")
        # not while a clear is running
        app.clear_pending = True
        try:
            app.open_settings()
            self.assertEqual(app.status_var.get(), app.U(app.tr("settings.busy")))
            self.assertEqual(app.apply_settings({"language": "ar"}), app.tr("settings.busy"))
            self.assertEqual(app.tr.lang, "en")
        finally:
            app.clear_pending = False


if __name__ == "__main__":
    unittest.main()
