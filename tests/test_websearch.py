"""Web search for a fault code: search text, link encoding, and no VIN ever sent."""

import unittest
from datetime import date
from urllib.parse import parse_qs, urlparse

from cardiag import websearch as ws
from cardiag.diag import load_brand
from cardiag.obd import dtc as dtc_mod
from cardiag.sim.vehicle import SIM_VIN
from cardiag.vehicle_ident import SRC_LOCAL, VehicleIdent

TOYOTA_VIN = "JTDBR32E7F0123456"    # made up: Toyota WMI, F = 2015
LEXUS_VIN = "JTHBK1GG3E2123456"     # made up: Lexus WMI, E = 2014
OTHER_VIN = "XTAZZZ1KZBW123456"     # made up: a WMI not in our table


class VinDecodeTests(unittest.TestCase):
    def test_make_from_vin(self):
        self.assertEqual(ws.make_from_vin(TOYOTA_VIN), "Toyota")
        self.assertEqual(ws.make_from_vin(LEXUS_VIN), "Lexus")
        self.assertEqual(ws.make_from_vin("4T1BF1FK5FU123456"), "Toyota")
        self.assertIsNone(ws.make_from_vin(OTHER_VIN))

    def test_year_from_vin(self):
        today = date(2026, 12, 7)
        self.assertEqual(ws.year_from_vin(TOYOTA_VIN, today), 2015)
        self.assertEqual(ws.year_from_vin(LEXUS_VIN, today), 2014)
        self.assertEqual(ws.year_from_vin("JTDBR32E7A0123456", today), 2010)
        self.assertIsNone(ws.year_from_vin("JTDBR32E7Y0123456", today))   # 2030: future
        self.assertIsNone(ws.year_from_vin("JTDBR32E700123456", today))   # 0 is no year

    def test_bad_vins_give_nothing(self):
        for vin in (None, "", "-", "JTDBR32E7F012345", "JTDBR32E7F01234567",
                    "JTDBR32E7FO123456"):         # too short, too long, letter O
            self.assertIsNone(ws.make_from_vin(vin), vin)
            self.assertIsNone(ws.year_from_vin(vin), vin)

    def test_vehicle_for_search(self):
        brand = load_brand("toyota")
        self.assertEqual(ws.brand_make(brand), "Toyota")
        self.assertEqual(ws.vehicle_for_search(LEXUS_VIN, brand).make, "Lexus")
        # no VIN: the brand file still gives the make, but no year
        self.assertEqual(ws.vehicle_for_search(None, brand), ws.Vehicle("Toyota"))
        self.assertEqual(ws.vehicle_for_search(None, None), ws.Vehicle())
        self.assertEqual(ws.vehicle_for_search(OTHER_VIN, None), ws.Vehicle())


    def test_vehicle_with_nhtsa_model_and_engine(self):
        camry = "4T1B11HK4JU000123"                          # made up, Camry 2018
        ident = VehicleIdent(camry, SRC_LOCAL, make="TOYOTA", model="Camry", year=2018,
                             displacement_l="2.5")
        car = ws.vehicle_for_search(camry, None, ident)
        self.assertEqual(car, ws.Vehicle("Toyota", "Camry", 2018, "2.5L"))
        self.assertEqual(ws.search_query("P0171", car), "P0171 Toyota Camry 2018 2.5L")
        # the result of another VIN is ignored
        self.assertEqual(ws.vehicle_for_search(TOYOTA_VIN, None, ident),
                         ws.Vehicle("Toyota", year=2015))
        # a make our table does not know comes from NHTSA
        other = VehicleIdent(OTHER_VIN, SRC_LOCAL, make="LADA", model="Niva", year=2011)
        self.assertEqual(ws.vehicle_for_search(OTHER_VIN, None, other),
                         ws.Vehicle("Lada", "Niva", 2011))


class QueryTests(unittest.TestCase):
    def test_code_with_car(self):
        car = ws.Vehicle("Toyota", "Camry", 2015)
        self.assertEqual(ws.search_query("P0171", car), "P0171 Toyota Camry 2015")
        self.assertEqual(ws.search_query("p0171", ws.Vehicle("Toyota", year=2015)),
                         "P0171 Toyota 2015")
        self.assertEqual(ws.search_query("P0171", ws.Vehicle("Toyota")), "P0171 Toyota")

    def test_unknown_car_uses_english_title(self):
        title = dtc_mod.lookup("P0171", "en")[0]
        self.assertEqual(ws.search_query("P0171"), f"P0171 {title}")
        self.assertEqual(ws.search_query("P0171", ws.Vehicle(year=2015)), f"P0171 {title}")

    def test_code_without_title(self):
        self.assertEqual(ws.search_query("P1604"), "P1604")      # manufacturer code
        self.assertEqual(ws.search_query("B2799", ws.Vehicle("Toyota")), "B2799 Toyota")

    def test_failure_type_left_out(self):
        self.assertEqual(ws.search_query("C1241-1F", ws.Vehicle("Toyota")), "C1241 Toyota")

    def test_arabic(self):
        self.assertEqual(ws.search_query("P0171", ws.Vehicle("Toyota", year=2015), "ar"),
                         "P0171 Toyota 2015 عطل")
        title, status = dtc_mod.lookup("P0171", "ar")
        self.assertIn(status, (dtc_mod.KNOWN, dtc_mod.ENGLISH_ONLY))
        self.assertEqual(ws.search_query("P0171", lang="ar"), f"P0171 {title}")


class UrlTests(unittest.TestCase):
    def test_google(self):
        url = ws.search_url(ws.GOOGLE, "P0171 Toyota Camry 2015")
        self.assertEqual(url, "https://www.google.com/search?q=P0171+Toyota+Camry+2015&hl=en")

    def test_youtube(self):
        url = ws.search_url(ws.YOUTUBE, "P0171 Toyota", "ar")
        self.assertEqual(url, "https://www.youtube.com/results?search_query=P0171+Toyota&hl=ar")

    def test_special_characters_are_encoded(self):
        query = 'P0101 Mass/Volume Air Flow "A" Range & Performance #1 تويوتا'
        url = ws.search_url(ws.GOOGLE, query)
        tail = url.split("?", 1)[1]
        for ch in ' "&#/':
            self.assertNotIn(ch, tail.replace("&hl=", ""), ch)
        self.assertEqual(parse_qs(urlparse(url).query)["q"], [query])

    def test_unknown_site(self):
        with self.assertRaises(ValueError):
            ws.search_url("bing", "P0171")


class NoVinTests(unittest.TestCase):
    """The VIN must never be part of the search text or the link."""

    VINS = (TOYOTA_VIN, LEXUS_VIN, OTHER_VIN, SIM_VIN)

    def test_vin_never_in_query_or_url(self):
        brand = load_brand("toyota")
        for vin in self.VINS:
            for b in (None, brand):
                car = ws.vehicle_for_search(vin, b)
                for code in ("P0171", "B2799", "C1241-1F", "U0100"):
                    for lang in ("en", "ar"):
                        q = ws.search_query(code, car, lang)
                        self.assertNotIn(vin, q)
                        self.assertNotIn(vin[-6:], q)        # nor its serial number
                        for site in ws.SEARCH_SITES:
                            url = ws.search_url(site, q, lang)
                            self.assertNotIn(vin, url.upper())
                            self.assertNotIn(vin[-6:], url)

    def test_vin_like_text_is_removed(self):
        # even if a VIN reached a field by mistake, it is dropped
        car = ws.Vehicle(make="Toyota", model=TOYOTA_VIN)
        self.assertEqual(ws.search_query("P0171", car), "P0171 Toyota")
        car = ws.Vehicle(make=TOYOTA_VIN.lower())
        self.assertEqual(ws.search_query("P0171", car), "P0171")

    def test_vehicle_has_no_vin_field(self):
        self.assertEqual(set(ws.Vehicle.__dataclass_fields__), {"make", "model", "year", "engine"})


if __name__ == "__main__":
    unittest.main()
