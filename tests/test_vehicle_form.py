"""The model and engine the technician enters when NHTSA does not know the
car: checking the values, the texts, and the "Model and engine" window with
NHTSA's lists from the made-up vPIC file (tests/vpic_fixture.py). All VINs
here are made up.
"""

import json
import os
import tempfile
import unittest
from datetime import date

from cardiag.i18n import Translator
from cardiag.presentation import (engine_choice_text, engine_option_text, ident_engine_text,
                                  ident_source_text)
from cardiag.report import SessionSnapshot, build_report
from cardiag.vehicle_ident import (FOUND, NOT_FOUND, SRC_LOCAL, SRC_TECH, VehicleIdent,
                                   form_values, identify_offline, tech_ident)
from cardiag.vehicle_lists import ORIGIN_GULF, ORIGIN_NHTSA, EngineChoice, GulfList, ModelLists
from cardiag.vpic.catalog import EngineOption, VpicCatalog

try:
    from tests import vpic_fixture as fx
    from tests.test_report import WindowTestBase
except ImportError:                       # run from inside tests/
    import vpic_fixture as fx
    from test_report import WindowTestBase

VIN = fx.with_check_digit("ZZTA1CK40J0000001")
TODAY = date(2026, 12, 9)
EMPTY = {"make": "", "model": "", "year": "", "size": "", "cylinders": "",
         "engine_code": "", "fuel": ""}


# a made-up Gulf list for the made-up make of tests/vpic_fixture.py
GULF = {"makes": {"TESTMAKE": [
    {"name": "Roadster", "from": 2015, "to": None, "engines": [
        {"l": "1.2", "cyl": 3, "code": "ZZ12", "fuel": "gasoline", "source": "test",
         "verified": False},
        # the same engine as NHTSA's: shown once, as the Gulf line
        {"l": "2.5", "cyl": None, "code": "ZZ25", "fuel": "hybrid", "source": "test",
         "verified": True}]},
    {"name": "Desert", "from": 2016, "to": 2020, "engines": [
        {"l": "4.0", "cyl": 6, "code": None, "fuel": "diesel", "from": 2018,
         "source": "test", "verified": False}]}]}}


def gulf_list(folder):
    path = os.path.join(folder, "gulf.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(GULF, f)
    return GulfList(path)


def form(**values):
    return dict(EMPTY, **values)


class TechIdentTests(unittest.TestCase):
    def test_values_are_cleaned(self):
        ident, errors = tech_ident(VIN, form(
            make=" Mercedes-Benz ", model="  C-Class ", year="2015", size="2,0 L",
            cylinders="4", engine_code=" M274 ", fuel="gasoline"), TODAY)
        self.assertEqual(errors, {})
        self.assertEqual((ident.vin, ident.source), (VIN, SRC_TECH))
        self.assertEqual((ident.make, ident.model, ident.year), ("Mercedes-Benz", "C-Class", 2015))
        self.assertEqual((ident.displacement_text, ident.cylinders, ident.engine_model),
                         ("2.0L", 4, "M274"))
        self.assertEqual(ident.fuel, "Gasoline")

    def test_arabic_digits(self):
        ident, errors = tech_ident(VIN, form(year="٢٠١٨", size="٢٫٥", cylinders="٦"), TODAY)
        self.assertEqual(errors, {})
        self.assertEqual((ident.year, ident.displacement_text, ident.cylinders), (2018, "2.5L", 6))

    def test_every_field_is_optional(self):
        self.assertEqual(tech_ident(VIN, form(), TODAY), (None, {}))
        # make and year alone (they are filled in from the VIN) are not an entry
        self.assertEqual(tech_ident(VIN, form(make="BMW", year="2015"), TODAY), (None, {}))
        ident, _ = tech_ident(VIN, form(model="520i"), TODAY)
        self.assertEqual(ident.model, "520i")

    def test_wrong_values(self):
        for values, field in ((dict(year="1979"), "year"), (dict(year="2028"), "year"),
                              (dict(year="20x5"), "year"), (dict(size="0.2"), "size"),
                              (dict(size="1998"), "size"), (dict(size="big"), "size"),
                              (dict(cylinders="0"), "cylinders"),
                              (dict(cylinders="17"), "cylinders"),
                              (dict(cylinders="4.5"), "cylinders")):
            ident, errors = tech_ident(VIN, form(model="X", **values), TODAY)
            self.assertIsNone(ident, values)
            self.assertEqual(list(errors), [field], values)
        self.assertEqual(tech_ident(VIN, form(year="2027"), TODAY)[1], {})   # next year is fine

    def test_fuel_choices(self):
        tr = Translator("en")
        for key, word in (("diesel", "Diesel"), ("hybrid", "Hybrid"), ("electric", "Electric")):
            ident, _ = tech_ident(VIN, form(size="2.0", fuel=key), TODAY)
            self.assertEqual(ident.fuel_key, key)
            self.assertIn(word, ident_engine_text(ident, tr))
        ident, _ = tech_ident(VIN, form(size="2.0", fuel="gasoline"), TODAY)
        self.assertEqual(ident_engine_text(ident, tr), "2.0L")

    def test_form_starts_with_the_values_in_use(self):
        self.assertEqual(form_values(None, "BMW", 2015),
                         form(make="BMW", year="2015"))
        ident = VehicleIdent(VIN, SRC_LOCAL, make="TESTMAKE", model="Roadster", year=2018,
                             displacement_l="2.5", cylinders=4, engine_model="ZZ25",
                             fuel="Gasoline",
                             electrification="Strong HEV (Hybrid Electric Vehicle)")
        self.assertEqual(form_values(ident, "Other", 2017), form(
            make="TESTMAKE", model="Roadster", year="2018", size="2.5", cylinders="4",
            engine_code="ZZ25", fuel="hybrid"))

    def test_source_texts(self):
        tr = Translator("en")
        typed = VehicleIdent(VIN, SRC_TECH, model="Camry")
        self.assertEqual(ident_source_text(NOT_FOUND, tr, typed), tr("ident.state_tech"))
        self.assertEqual(ident_source_text(FOUND, tr, VehicleIdent(VIN, SRC_LOCAL)),
                         tr("ident.state_found"))
        self.assertEqual(engine_option_text(EngineOption("1.8", 4, None, "Gasoline"), tr),
                         "1.8L · 4 cyl.")
        self.assertEqual(engine_option_text(EngineOption(), tr), "-")

    def test_report_marks_the_technician_values(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            typed = VehicleIdent(VIN, SRC_TECH, make="TESTMAKE", model="Roadster",
                                 year=2018, displacement_l="1.6")
            report = build_report(SessionSnapshot(vin=VIN, ident=typed), tr, True)
            rows = dict(report.blocks[0].pairs)
            self.assertEqual(rows[tr("report.model")], "Roadster")
            self.assertEqual(rows[tr("report.ident_source")], tr("ident.state_tech"))
            report = build_report(SessionSnapshot(vin=VIN), tr, True)
            self.assertEqual(dict(report.blocks[0].pairs)[tr("report.ident_source")], "-")

    def test_make_alone_is_not_found(self):
        # the WMI gives the make, but no pattern gives the model
        with tempfile.TemporaryDirectory() as tmp:
            path = fx.build_db(tmp)
            res = identify_offline(fx.with_check_digit("ZZTC1CK40J0000001"), path)
        self.assertEqual((res.status, res.ident), (NOT_FOUND, None))


class ModelListTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.catalog = VpicCatalog(fx.build_db(cls.tmp.name))
        cls.gulf = gulf_list(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.catalog.close()
        cls.tmp.cleanup()

    def test_gulf_list_by_year(self):
        self.assertEqual(self.gulf.models_for("testmake", 2016), ["Roadster", "Desert"])
        self.assertEqual(self.gulf.models_for("TEST MAKE", 2021), ["Roadster"])
        self.assertEqual(self.gulf.models_for("Other", 2018), [])
        self.assertEqual(self.gulf.engines_for("TESTMAKE", "desert", 2017), [])
        diesel = self.gulf.engines_for("TESTMAKE", "Desert", 2018)[0]
        self.assertEqual((diesel.option.displacement_l, diesel.option.fuel), ("4.0", "Diesel"))
        self.assertEqual((diesel.origin, diesel.verified), (ORIGIN_GULF, False))

    def test_merged_with_nhtsa(self):
        lists = ModelLists(self.catalog, self.gulf)
        self.assertTrue(lists.has_nhtsa)
        self.assertEqual(lists.models_for("TESTMAKE", 2018), ["Desert", "Hauler", "Roadster"])
        roadster = lists.engines_for("TESTMAKE", "Roadster", 2018)
        self.assertEqual([c.option.engine_model for c in roadster], ["ZZ12", "ZZ25"])
        self.assertEqual({c.origin for c in roadster}, {ORIGIN_GULF})
        hauler = lists.engines_for("TESTMAKE", "Hauler", 2018)
        self.assertEqual({c.origin for c in hauler}, {ORIGIN_NHTSA})
        self.assertEqual(len(hauler), 3)

    def test_without_nhtsa(self):
        lists = ModelLists(None, self.gulf)
        self.assertFalse(lists.has_nhtsa)
        self.assertEqual(lists.models_for("TESTMAKE", 2018), ["Desert", "Roadster"])
        self.assertEqual(lists.models_for(None, 2018), [])

    def test_engine_line_names_its_list(self):
        tr = Translator("ar")
        line = engine_choice_text(EngineChoice(EngineOption("1.6", 4), ORIGIN_NHTSA), tr)
        self.assertIn("NHTSA", line)
        line = engine_choice_text(EngineChoice(EngineOption("1.6", 4), ORIGIN_GULF), tr)
        self.assertIn(tr("ident.origin_gulf"), line)


class VehicleFormTests(WindowTestBase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.catalog = VpicCatalog(fx.build_db(cls.tmp.name))
        cls.gulf = gulf_list(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.catalog.close()
        cls.tmp.cleanup()

    def window(self, ident=None, make="TESTMAKE", year=2018, lang="en", catalog=True):
        from cardiag.gui.vehicle_form import VehicleForm
        lists = ModelLists(self.catalog if catalog else None, self.gulf)
        return VehicleForm(self.root, Translator(lang), VIN, ident, make, year, lists)

    def test_pick_model_then_engine(self):
        for lang in ("en", "ar"):
            w = self.window(lang=lang)
            self.assertEqual(list(w.widgets["model"].cget("values")),
                             ["Desert", "Hauler", "Roadster"])
            w.vars["model"].set("Hauler")
            w.load_engines()
            engines = w.widgets["engine"].cget("values")
            self.assertEqual(len(engines), 4)             # 1.6, 2.0, 2.5 hybrid, Other
            self.assertIn(w.tr("ident.engine_other"), engines[-1])
            w.widgets["engine"].current(2)
            w.pick_engine()
            self.assertEqual((w.vars["size"].get(), w.vars["engine_code"].get()),
                             ("2.5", "ZZ25"))
            self.assertEqual(w.vars["fuel"].get(), w.tr("ident.fuel_hybrid"))
            w.submit()
            ident = w.result[0]
            self.assertEqual((ident.source, ident.model, ident.year), (SRC_TECH, "Hauler", 2018))
            self.assertTrue(ident.hybrid)

    def test_gulf_engines_come_first_with_their_origin(self):
        w = self.window()
        w.vars["model"].set("Roadster")
        w.load_engines()
        lines = w.widgets["engine"].cget("values")
        self.assertEqual(len(lines), 3)                   # 1.2, 2.5 (once), Other
        self.assertIn("ZZ12", lines[0])
        self.assertIn(w.tr("ident.origin_gulf"), lines[0])
        self.assertIn(w.tr("ident.origin_gulf_checked"), lines[1])
        w.widgets["engine"].current(0)
        w.pick_engine()
        self.assertEqual((w.vars["size"].get(), w.vars["cylinders"].get()), ("1.2", "3"))

    def test_other_engine_is_typed(self):
        w = self.window()
        w.vars["model"].set("Roadster")
        w.load_engines()
        w.widgets["engine"].current(len(w.engines))       # "Other"
        w.pick_engine()
        self.assertEqual(w.vars["size"].get(), "")
        w.vars["size"].set("1.4")
        w.vars["cylinders"].set("3")
        w.submit()
        self.assertEqual((w.result[0].displacement_text, w.result[0].cylinders), ("1.4L", 3))

    def test_year_changes_the_lists(self):
        w = self.window()
        w.vars["year"].set("2014")
        w.load_models()
        self.assertEqual(list(w.widgets["model"].cget("values")), [])
        self.assertTrue(w.hint.winfo_manager())
        self.assertIn("NHTSA", w.hint.cget("text"))

    def test_wrong_value_keeps_the_window_open(self):
        w = self.window()
        w.vars["cylinders"].set("40")
        w.submit()
        self.assertIsNone(w.result)
        self.assertTrue(w.winfo_exists())
        self.assertTrue(w.errors["cylinders"].winfo_manager())

    def test_without_the_database(self):
        w = self.window(make=None, year=None, catalog=False)
        self.assertEqual(list(w.widgets["model"].cget("values")), [])
        self.assertTrue(w.hint.winfo_manager())
        w.vars["model"].set("520i")
        w.submit()
        self.assertEqual(w.result[0].model, "520i")

    def test_starts_with_nhtsa_values_and_empty_removes(self):
        ident = VehicleIdent(VIN, SRC_LOCAL, make="TESTMAKE", model="Roadster", year=2018)
        w = self.window(ident=ident)
        self.assertEqual(w.vars["model"].get(), "Roadster")
        w.vars["model"].set("")
        w.submit()
        self.assertEqual(w.result, (None,))

    def test_cancel(self):
        w = self.window()
        w.cancel()
        self.assertIsNone(w.result)


if __name__ == "__main__":
    unittest.main()
