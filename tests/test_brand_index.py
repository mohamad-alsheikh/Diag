"""Brand screen: the brand list file, the search filter, tile layout and the
brand -> mode switch (full app for a ready brand, generic OBD2 otherwise)."""

import os
import tempfile
import unittest
from unittest.mock import patch

from cardiag import brand_index as bi
from cardiag.diag import BrandDataError, list_brands, load_brand
from cardiag.i18n import rtl_marks
from cardiag.websearch import vehicle_for_search

REQUESTED = ("Toyota", "Lexus", "Nissan", "Infiniti", "Mitsubishi", "Honda", "Mazda", "Hyundai",
             "Kia", "Genesis", "Mercedes-Benz", "BMW", "Audi", "Volkswagen", "Porsche",
             "Land Rover", "Jaguar", "Ford", "Chevrolet", "GMC", "Cadillac", "Dodge", "Jeep",
             "Chrysler", "Suzuki", "Isuzu", "Subaru", "Peugeot", "Renault", "Volvo", "MG",
             "Chery", "Geely", "Haval", "Changan")
# brands that sell only electric cars: no OBD2, so they are not listed
ELECTRIC_ONLY = ("tesla", "byd", "polestar", "lucid", "rivian", "zeekr", "avatr", "voyah")


def keys(entries):
    return [e.key for e in entries]


class BrandIndexFileTests(unittest.TestCase):
    def setUp(self):
        self.entries = bi.load_brand_index()

    def test_every_requested_brand_is_listed(self):
        names = {e.name("en") for e in self.entries}
        self.assertEqual([b for b in REQUESTED if b not in names], [])
        self.assertGreater(len(self.entries), len(REQUESTED))

    def test_electric_only_brands_are_not_listed(self):
        self.assertEqual([e.key for e in self.entries if e.key in ELECTRIC_ONLY], [])
        names = {bi.normalize(e.name("en")) for e in self.entries}
        self.assertFalse(names & set(ELECTRIC_ONLY))
        self.assertEqual(bi.filter_brands(self.entries, "tesla"), [])
        self.assertEqual(bi.filter_brands(self.entries, "تسلا"), [])

    def test_names_in_both_languages(self):
        for e in self.entries:
            self.assertTrue(e.name("en").strip() and e.name("ar").strip(), e.key)
            self.assertNotEqual(e.name("en"), e.name("ar"), e.key)
        self.assertEqual(len(set(keys(self.entries))), len(self.entries))

    def test_only_toyota_is_ready(self):
        self.assertEqual([e.key for e in self.entries if e.ready], ["toyota"])
        self.assertEqual(self.entries[0].key, "toyota")

    def test_ready_brands_have_a_brand_file(self):
        for e in self.entries:
            if e.ready:
                self.assertIn(e.brand_file, list_brands())
                self.assertTrue(load_brand(e.brand_file).modules)

    def test_index_file_is_not_a_brand(self):
        self.assertNotIn("index", list_brands())

    def test_bad_files_are_refused(self):
        good = {"key": "x", "en": "X", "ar": "س", "ready": False}
        for bad in ({}, {"brands": []},
                    {"brands": [good, good]},                                  # same key
                    {"brands": [{**good, "ar": ""}]},                          # no Arabic
                    {"brands": [{**good, "ready": "yes"}]},                    # not true/false
                    {"brands": [{**good, "ready": True}]}):                    # no brand file
            with self.assertRaises(BrandDataError, msg=bad):
                bi.parse_index(bad)


class FilterTests(unittest.TestCase):
    def setUp(self):
        self.entries = bi.load_brand_index()

    def find(self, text):
        return keys(bi.filter_brands(self.entries, text))

    def test_empty_search_shows_everything(self):
        self.assertEqual(self.find(""), keys(self.entries))
        self.assertEqual(self.find("   "), keys(self.entries))

    def test_english_any_case_and_part_of_name(self):
        self.assertEqual(self.find("toy"), ["toyota"])
        self.assertEqual(self.find("BMW"), ["bmw"])
        self.assertEqual(self.find("bmw"), ["bmw"])
        self.assertIn("mercedes", self.find("mercedes benz"))
        self.assertIn("mercedes", self.find("Mercedes-Benz"))
        self.assertIn("citroen", self.find("citroen"))        # Citroën without the dots

    def test_arabic(self):
        self.assertEqual(self.find("تويو"), ["toyota"])
        self.assertEqual(self.find("اودي"), ["audi"])           # أودي without the hamza
        self.assertIn("mercedes", self.find("بنز"))
        self.assertIn("hyundai", self.find("هيونداى"))           # final ى written as ى
        self.assertEqual(self.find(rtl_marks("نيسان")), ["nissan"])   # direction marks ignored

    def test_other_spellings(self):
        self.assertEqual(self.find("جمس"), ["gmc"])
        self.assertEqual(self.find("range rover"), ["landrover"])
        self.assertEqual(self.find("رنج روفر"), ["landrover"])
        self.assertEqual(self.find("VW"), ["volkswagen"])

    def test_no_match(self):
        self.assertEqual(self.find("zzzz"), [])

    def test_normalize(self):
        self.assertEqual(bi.normalize("Mercedes-Benz"), "mercedesbenz")
        self.assertEqual(bi.normalize("أُودي"), "اودي")
        self.assertEqual(bi.normalize("Rolls‑Royce "), "rollsroyce")


class LayoutTests(unittest.TestCase):
    def test_columns_fit_the_width(self):
        self.assertEqual(bi.grid_columns(1200, 176), 6)
        self.assertEqual(bi.grid_columns(100, 176), 2)       # never fewer than 2
        self.assertEqual(bi.grid_columns(5000, 176), 8)      # never more than 8

    def test_tiles_start_on_the_right_in_arabic(self):
        self.assertEqual(bi.grid_positions(4, 3), [(0, 0), (0, 1), (0, 2), (1, 0)])
        self.assertEqual(bi.grid_positions(4, 3, rtl=True), [(0, 2), (0, 1), (0, 0), (1, 2)])

    def test_web_search_uses_the_chosen_brand(self):
        nissan = bi.find_brand(bi.load_brand_index(), "nissan")
        self.assertEqual(vehicle_for_search(None, nissan).make, "Nissan")
        self.assertIsNone(bi.find_brand(bi.load_brand_index(), "nope"))


class BrandScreenWindowTests(unittest.TestCase):
    """The real window, hidden: brand screen first, then the right mode."""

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
        self.root.update()

    def tearDown(self):
        self.app.on_close()
        self.env.stop()
        self.tmp.cleanup()

    def tabs(self):
        return [self.app.nb.tab(t, "text").strip() for t in self.app.nb.tabs()]

    def wait(self, cond, timeout=10.0):
        import time
        end = time.monotonic() + timeout
        while not cond():
            if time.monotonic() > end:
                self.fail("timed out")
            self.root.update()
            time.sleep(0.01)

    def open_main(self, key):
        """Brand tile -> step 2 -> connect to the simulator -> step 3."""
        self.app.choose_brand(bi.find_brand(self.app.brand_entries, key) if key else None)
        self.assertEqual(self.app.screen, "connect")
        self.app.connect()
        self.wait(lambda: self.app.obd is not None and not self.app.connecting)
        self.app.read_vin()                                 # Connect does not read it
        self.wait(lambda: not self.app.vin_reading)
        self.app.continue_to_main()
        self.assertEqual(self.app.screen, "main")

    def test_opens_on_the_brand_screen(self):
        self.assertEqual(self.app.screen, "home")
        self.app.home.query.set("toy")
        self.root.update()
        self.assertEqual(keys(self.app.home.visible()), ["toyota"])

    def test_ready_brand_opens_full_app(self):
        self.open_main("toyota")
        self.assertIsNotNone(self.app.brand)
        self.assertIn(self.app.tr("menu.units"), self.tabs())
        self.assertTrue(any(k.startswith("modules:") for k in self.app.units_page.rows))

    def test_other_brand_opens_generic_obd2(self):
        # Lexus: not ready yet, and the simulator's Toyota VIN is of the same family
        self.open_main("lexus")
        self.assertIsNone(self.app.brand)
        # the control units are the OBD2 units only; live data is on their pages
        self.assertIn(self.app.tr("menu.units"), self.tabs())
        self.assertFalse(any(k.startswith("modules:") for k in self.app.units_page.rows))
        self.assertIn("live", self.app.menu.keys())
        self.app.choose_brand(None)                     # ignored: not on the brand screen
        self.assertEqual(self.app.choice.key, "lexus")

    def test_escape_goes_back_and_clears_search(self):
        self.open_main(None)                             # Generic OBD2 tile
        self.assertFalse(any(k.startswith("modules:") for k in self.app.units_page.rows))
        self.app._on_escape()                            # step 3 -> step 2
        self.wait(lambda: self.app.screen == "connect")
        self.app._on_escape()                            # step 2 -> brands
        self.wait(lambda: self.app.screen == "home")
        self.assertIsNone(self.app.choice)
        self.app.home.query.set("kia")
        self.app._on_escape()
        self.assertEqual(self.app.home.query.get(), "")

    def test_language_change_on_brand_screen(self):
        self.app.change_language("ar")
        self.assertEqual(self.app.screen, "home")
        self.assertTrue(self.app.home.tr.rtl)


if __name__ == "__main__":
    unittest.main()
