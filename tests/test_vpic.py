"""Offline VIN decoding with NHTSA's vPIC data: the converter, the decoder
(a port of NHTSA's spVinDecode), and the model/engine shown in the app.

The decoder is tested on a tiny made-up dump (tests/vpic_fixture.py). When
the real vPIC file is installed, it is also compared with answers recorded
once from NHTSA's online decoder (tests/data/nhtsa_decodevin.json). The
tests never go online.
"""

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from cardiag import vpic
from cardiag.i18n import Translator
from cardiag.presentation import ident_engine_text, ident_source_text, vehicle_name
from cardiag.vehicle_ident import (FOUND, NO_DATABASE, NOT_FOUND, SRC_LOCAL, VehicleIdent,
                                   from_vpic, identify_offline)
from cardiag.vpic.catalog import EngineOption, VpicCatalog, litres
from cardiag.vpic.convert import convert, unescape
from cardiag.vpic.decoder import (VpicDecoder, VpicUnavailable, check_digit, key_chars,
                                  key_matches, vin_descriptor, vin_wmi)

try:
    from tests import vpic_fixture as fx
except ImportError:                       # run from inside tests/
    import vpic_fixture as fx

NOW = datetime(2026, 12, 9, 12, 0)
ROADSTER = fx.with_check_digit("ZZTA1CK40J0000001")   # made up, 2018
REFERENCE = Path(__file__).with_name("data") / "nhtsa_decodevin.json"


class HelperTests(unittest.TestCase):
    def test_check_digit(self):
        # made-up VINs whose check digits NHTSA accepts (see the reference file)
        self.assertEqual(check_digit("4T1B11HK4JU000123", True), "4")
        self.assertEqual(check_digit("1HGCV1F38KA000123", True), "8")
        self.assertEqual(check_digit("5TFDY5F17LX000001", True), "7")
        self.assertEqual(check_digit("1N4AL3AP2JC000001"), "2")
        self.assertEqual(check_digit("4T1B11HK4JU00012"), "")         # too short
        self.assertEqual(check_digit("4T1B11HK4UU000123", True), "?")  # U is no year
        self.assertEqual(check_digit("ZZTA1CK40J000000A", True), "?")  # letter at the end
        # an X check digit (remainder 10)
        vin = next(v for v in (fx.with_check_digit("ZZTA1CK40J00000%02d" % n)
                               for n in range(100)) if v[8] == "X")
        self.assertEqual(check_digit(vin, True), "X")

    def test_wmi_and_descriptor(self):
        self.assertEqual(vin_wmi("4T1B11HK4JU000123"), "4T1")
        self.assertEqual(vin_wmi("1G9AB123456789012"), "1G9789")   # small maker
        self.assertEqual(vin_descriptor("4T1B11HK4JU000123"), "4T1B11HK*JU")
        self.assertEqual(vin_descriptor("1G9AB123456789012"), "1G9AB123*56789")
        self.assertEqual(vin_descriptor(""), "*" * 11)

    def test_key_matching(self):
        self.assertTrue(key_matches("*1", "A1CK4|J0000001"))
        self.assertFalse(key_matches("*1", "A2CK4|J0000001"))
        self.assertTrue(key_matches("*[2-3]", "A3CK4|J0000001"))
        self.assertFalse(key_matches("*[2-3]", "A4CK4|J0000001"))
        self.assertTrue(key_matches("*****|*0", "A1CK4|J0000001"))
        self.assertTrue(key_matches("[A-C]", "B1CK4|J"))
        self.assertFalse(key_matches("[1-A]", "Z"))                 # NHTSA's '1-A' quirk
        self.assertEqual(key_chars("*[2-3]#"),
                         {(2, "2"), (2, "3")} | {(3, d) for d in "0123456789"})

    def test_copy_unescape(self):
        self.assertIsNone(unescape(r"\N"))
        self.assertEqual(unescape(r"a\tb\\c"), "a\tb\\c")
        self.assertEqual(unescape("plain"), "plain")


class ConverterTests(unittest.TestCase):
    def test_builds_the_tables_and_lookups(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = fx.build_db(tmp)
            self.assertFalse(os.path.exists(path + ".part"))
            db = sqlite3.connect(path)
            try:
                self.assertEqual(db.execute("SELECT count(*) FROM pattern").fetchone()[0], 12)
                self.assertEqual(db.execute(
                    "SELECT name FROM lookup WHERE tbl = 'model' AND id = '30'").fetchone()[0],
                    "Roadster")
                self.assertEqual(db.execute(
                    "SELECT tbl FROM element_lookup WHERE elementid = 5").fetchone()[0],
                    "bodystyle")
                meta = dict(db.execute("SELECT key, value FROM meta"))
                self.assertEqual(meta["source_file"], "vpic_test.sql")
                self.assertIn("public domain", meta["license"])
                # booleans are stored as 0/1
                self.assertEqual(db.execute(
                    "SELECT tobeqced FROM vinschema WHERE id = 101").fetchone()[0], 1)
            finally:
                db.close()

    def test_refuses_a_file_that_is_not_vpic(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                fx.build_db(tmp, skip=("pattern",))
            self.assertFalse(os.path.exists(os.path.join(tmp, "vpic.sqlite")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "vpic.sqlite.part")))

    def test_keeps_an_old_file_until_the_new_one_is_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = fx.build_db(tmp)
            size = os.path.getsize(path)
            bad = os.path.join(tmp, "bad.sql")
            with open(bad, "w", encoding="utf-8") as f:
                f.write("-- not a dump\n")
            with self.assertRaises(ValueError):
                convert(bad, path)
            self.assertEqual(os.path.getsize(path), size)

    def test_default_path_is_in_the_settings_folder(self):
        with patch.dict(os.environ, {"CARDIAG_SETTINGS_DIR": "C:\\x"}):
            self.assertEqual(vpic.default_db_path(), Path("C:\\x") / "vpic.sqlite")


class DecoderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = fx.build_db(cls.tmp.name)
        cls.dec = VpicDecoder(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.dec.close()
        cls.tmp.cleanup()

    def decode(self, vin, year=None):
        return self.dec.decode(vin, year, now=NOW)

    def test_decodes_model_engine_and_body(self):
        r = self.decode(ROADSTER)
        self.assertTrue(r.decoded)
        self.assertEqual(r.error_codes, [0])
        self.assertEqual(r.value("Make"), "TESTMAKE")             # from the model
        self.assertEqual(r.value("Model"), "Roadster")
        self.assertEqual(r.value("ModelYear"), "2018")
        self.assertEqual(r.value("BodyClass"), "Sedan/Saloon")
        self.assertEqual(r.value("Series"), "XLE")
        self.assertEqual(r.value("PlantCountry"), "UNITED STATES (USA)")
        self.assertEqual(r.value("Manufacturer"), "TESTMOTOR CORPORATION")
        self.assertEqual(r.value("VehicleType"), "PASSENGER CAR")
        # the engine model brings its own values; displacement is converted
        self.assertEqual(r.value("EngineModel"), "ZZ25")
        self.assertEqual(r.value("DisplacementL"), "2.5")
        self.assertEqual(r.value("DisplacementCC"), "2500")
        self.assertEqual(r.value("FuelTypePrimary"), "Gasoline")
        self.assertIn("HEV", r.value("ElectrificationLevel"))
        self.assertEqual(r.value("EngineCylinders"), "4")         # a formula pattern
        self.assertEqual(r.value("DriveType"), "FWD/Front-Wheel Drive")   # vehicle specs
        self.assertEqual(r.value("VehicleDescriptor"), "ZZTA1CK4*J0")

    def test_hidden_values(self):
        r = self.decode(ROADSTER)
        codes = {f.code for f in r.fields}
        self.assertNotIn("Trim", codes)              # its schema waits for NHTSA's check
        self.assertNotIn("NCSABodyType", codes)      # private element
        self.assertNotIn("ManufacturerId", codes)    # not a decoded element

    def test_other_model_and_bracket_pattern(self):
        r = self.decode(fx.with_check_digit("ZZTB2CK40J0000001"))
        self.assertEqual(r.value("Model"), "Hauler")
        self.assertEqual(r.value("BodyClass"), "Hatchback/Liftback/Notchback")
        self.assertIsNone(r.value("DriveType"))      # the spec is for Roadster sedans

    def test_bad_check_digit_still_decodes(self):
        vin = ROADSTER[:8] + ("1" if ROADSTER[8] != "1" else "2") + ROADSTER[9:]
        r = self.decode(vin)
        self.assertEqual(r.error_codes, [1])
        self.assertEqual(r.value("Model"), "Roadster")

    def test_unknown_or_not_public_maker(self):
        for wmi in ("ZZX", "ZZP"):
            r = self.decode(fx.with_check_digit(wmi + ROADSTER[3:]))
            self.assertIn(7, r.error_codes, wmi)
            self.assertFalse(r.decoded)

    def test_short_vin_and_bad_characters(self):
        r = self.decode(ROADSTER[:16])
        self.assertIn(6, r.error_codes)
        r = self.decode(ROADSTER[:9] + "U" + ROADSTER[10:])      # U is no year code
        self.assertIn(400, r.error_codes)
        self.assertIn(11, r.error_codes)
        self.assertIn("10:U", r.value("AdditionalErrorText"))

    def test_unused_position_is_reported(self):
        vin = fx.with_check_digit("ZZTA1CM40J0000001")           # M at 7: no pattern
        r = self.decode(vin)
        self.assertEqual(r.error_codes, [14])
        self.assertIn("7", r.value("AdditionalErrorText"))
        self.assertEqual(r.value("PossibleValues"), "(7:K)")

    def test_digit_in_position_7_uses_the_year_that_has_data(self):
        # for cars a digit there means 1980-2009; there is no data for 1988,
        # so NHTSA's rule takes 2018 (the other year with that letter)
        r = self.decode(fx.with_check_digit("ZZTA1C740J0000001"))
        self.assertEqual(r.value("ModelYear"), "2018")

    def test_given_year_and_descriptor(self):
        r = self.decode(ROADSTER, 2016)
        self.assertEqual(r.value("ModelYear"), "2016")
        self.assertIn(12, r.error_codes)              # differs from the VIN's year
        # a descriptor listed by NHTSA fixes the year (2019, not G = 2016)
        r = self.decode(fx.with_check_digit("ZZTB1CK40G0000001"))
        self.assertEqual(r.value("ModelYear"), "2019")

    def test_missing_or_bad_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(VpicUnavailable):
                VpicDecoder(os.path.join(tmp, "none.sqlite"))
            bad = os.path.join(tmp, "bad.sqlite")
            with open(bad, "w") as f:
                f.write("not a database")
            with self.assertRaises(VpicUnavailable):
                VpicDecoder(bad)

    def test_opened_read_only(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.dec.db.execute("DELETE FROM pattern")


def real_db_path():
    """The installed vPIC file, if any (CARDIAG_VPIC_DB or %APPDATA%)."""
    path = os.environ.get("CARDIAG_VPIC_DB")
    if not path and os.environ.get("APPDATA"):
        path = os.path.join(os.environ["APPDATA"], "CarDiag", vpic.DB_NAME)
    return path if path and os.path.isfile(path) else None


class NhtsaReferenceTests(unittest.TestCase):
    """The real database against answers recorded from NHTSA's website."""

    FIELDS = {"Make": "Make", "Model": "Model", "Model Year": "ModelYear",
              "Trim": "Trim", "Series": "Series", "Body Class": "BodyClass",
              "Drive Type": "DriveType", "Engine Number of Cylinders": "EngineCylinders",
              "Displacement (L)": "DisplacementL", "Engine Model": "EngineModel",
              "Fuel Type - Primary": "FuelTypePrimary",
              "Electrification Level": "ElectrificationLevel",
              "Transmission Style": "TransmissionStyle", "Plant Country": "PlantCountry",
              "Vehicle Type": "VehicleType", "Manufacturer Name": "Manufacturer",
              "Error Code": "ErrorCode"}

    def test_reference_file(self):
        data = json.loads(REFERENCE.read_text(encoding="utf-8"))
        self.assertIn("public domain", data["_license"])
        self.assertGreaterEqual(len(data["cases"]), 20)
        for key in data["cases"]:
            vin = key.split("|")[0]
            self.assertIn(len(vin), (16, 17), vin)

    def test_matches_nhtsa(self):
        path = real_db_path()
        if path is None:
            self.skipTest("the NHTSA vPIC file is not installed")
        data = json.loads(REFERENCE.read_text(encoding="utf-8"))["cases"]
        dec = VpicDecoder(path)
        try:
            for key, expected in data.items():
                vin, year = key.split("|")
                r = dec.decode(vin, int(year) if year else None, now=NOW)
                for name, code in self.FIELDS.items():
                    want = (expected.get(name) or "").strip().lower()
                    got = (r.value(code) or "").strip().lower()
                    if want == "not applicable":
                        want = ""
                    self.assertEqual(got, want, f"{key} {name}")
        finally:
            dec.close()


class VehicleIdentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = fx.build_db(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_found(self):
        res = identify_offline(ROADSTER, self.path)
        self.assertEqual(res.status, FOUND)
        ident = res.ident
        self.assertEqual((ident.vin, ident.source), (ROADSTER, SRC_LOCAL))
        self.assertEqual((ident.make, ident.model, ident.year), ("TESTMAKE", "Roadster", 2018))
        self.assertEqual((ident.cylinders, ident.engine_model), (4, "ZZ25"))
        self.assertEqual(ident.displacement_text, "2.5L")
        self.assertTrue(ident.hybrid)
        self.assertFalse(ident.electric)

    def test_not_found_and_no_database(self):
        self.assertEqual(identify_offline(fx.with_check_digit("ZZX" + ROADSTER[3:]),
                                          self.path).status, NOT_FOUND)
        with tempfile.TemporaryDirectory() as tmp:
            res = identify_offline(ROADSTER, os.path.join(tmp, "vpic.sqlite"))
        self.assertEqual(res.status, NO_DATABASE)
        self.assertIsNone(res.ident)

    def test_default_path_from_settings_folder(self):
        with patch.dict(os.environ, {"CARDIAG_SETTINGS_DIR": self.tmp.name}):
            self.assertEqual(identify_offline(ROADSTER).status, FOUND)

    def test_broken_database_is_no_database(self):
        with patch("cardiag.vehicle_ident.VpicDecoder.decode",
                   side_effect=sqlite3.DatabaseError("disk")):
            self.assertEqual(identify_offline(ROADSTER, self.path).status, NO_DATABASE)

    def test_from_vpic_needs_make_or_model(self):
        dec = VpicDecoder(self.path)
        try:
            r = dec.decode(fx.with_check_digit("ZZX" + ROADSTER[3:]), now=NOW)
        finally:
            dec.close()
        self.assertIsNone(from_vpic(r))

    def test_displacement_text(self):
        for value, text in (("2.5", "2.5L"), ("3", "3.0L"), ("1.598", "1.6L"),
                            ("2.45", "2.45L"), (None, None), ("x", None), ("0", None)):
            self.assertEqual(VehicleIdent("V", SRC_LOCAL, displacement_l=value)
                             .displacement_text, text, value)

    def test_electric(self):
        ev = VehicleIdent("V", SRC_LOCAL, electrification="BEV (Battery Electric Vehicle)")
        self.assertTrue(ev.electric)
        self.assertFalse(ev.hybrid)
        self.assertTrue(VehicleIdent("V", SRC_LOCAL,
                                     electrification="PHEV (Plug-in Hybrid)").hybrid)


class CatalogTests(unittest.TestCase):
    """The model and engine lists for the window where the technician picks
    the car by hand."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cat = VpicCatalog(fx.build_db(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.cat.close()
        cls.tmp.cleanup()

    def test_models_of_a_make_and_year(self):
        self.assertEqual(self.cat.models_for("TESTMAKE", 2018), ["Hauler", "Roadster"])
        self.assertEqual(self.cat.models_for("testmake", None), ["Hauler", "Roadster"])
        self.assertEqual(self.cat.models_for("TESTMAKE", 2014), [])
        self.assertEqual(self.cat.models_for("NOSUCHMAKE", 2018), [])

    def test_engines_follow_the_model_patterns(self):
        hybrid = EngineOption("2.5", None, "ZZ25", "Gasoline",
                              "Strong HEV (Hybrid Electric Vehicle)")
        # the "**C" engine fits both models; "B*D" and "B*E" only the Hauler
        self.assertEqual(self.cat.engines_for("TESTMAKE", "Roadster", 2018), [hybrid])
        self.assertEqual(self.cat.engines_for("TESTMAKE", "hauler", 2018), [
            EngineOption("1.6"), EngineOption("2.0"), hybrid])
        self.assertEqual(self.cat.engines_for("TESTMAKE", "Roadster", 2014), [])
        self.assertEqual(self.cat.engines_for("TESTMAKE", "Nope", 2018), [])

    def test_litres(self):
        self.assertEqual(litres("2"), "2.0")
        self.assertEqual(litres("1.598"), "1.6")
        self.assertIsNone(litres("1998"))
        self.assertIsNone(litres("abc"))
        self.assertIsNone(litres(None))

    def test_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            VpicCatalog(os.path.join(self.tmp.name, "none.sqlite"))


class IdentTextTests(unittest.TestCase):
    def test_engine_text(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            ident = VehicleIdent("V", SRC_LOCAL, displacement_l="2.5", cylinders=4,
                                 engine_model="A25A-FKS",
                                 electrification="Strong HEV (Hybrid Electric Vehicle)")
            text = ident_engine_text(ident, tr)
            first = ["2.5L", tr("ident.cylinders", count=4)]
            if tr.rtl:                  # the number stays next to its Arabic word
                first.reverse()
            self.assertEqual(text, " · ".join(first + ["A25A-FKS", tr("ident.hybrid")]))
            self.assertIsNone(ident_engine_text(VehicleIdent("V", SRC_LOCAL), tr))
            self.assertIsNone(ident_engine_text(None, tr))
        tr = Translator("en")
        self.assertEqual(ident_engine_text(VehicleIdent(
            "V", SRC_LOCAL, electrification="BEV (Battery Electric Vehicle)"), tr), "Electric")

    def test_source_text(self):
        tr = Translator("en")
        self.assertEqual(ident_source_text(None, tr), "-")
        for state in ("pending", FOUND, NOT_FOUND, NO_DATABASE):
            self.assertNotEqual(ident_source_text(state, tr), f"ident.state_{state}")
        self.assertIn("NHTSA", ident_source_text(FOUND, tr))

    def test_vehicle_name(self):
        self.assertEqual(vehicle_name("Toyota", "Camry"), "Toyota Camry")
        self.assertEqual(vehicle_name("Toyota", None), "Toyota")
        self.assertEqual(vehicle_name(None, "Camry"), "Camry")
        self.assertEqual(vehicle_name("Mercedes-Benz", "Benz"), "Mercedes-Benz")
        self.assertIsNone(vehicle_name(None, None))


if __name__ == "__main__":
    unittest.main()
