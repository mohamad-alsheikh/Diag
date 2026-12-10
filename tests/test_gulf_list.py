"""Checks on our Gulf model and engine list (cardiag/data/vehicles/gulf.json).

The list is a draft: every engine line needs a `source` and `verified`, and
no line may be verified until the technician confirms it on a real car.
"""

import json
import unittest
from decimal import Decimal

from cardiag.vehicle_ident import FUELS
from cardiag.vehicle_lists import GULF_FILE, _norm, gulf_list

BRAND_INDEX = GULF_FILE.parent.parent / "brands" / "index.json"


class GulfFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(GULF_FILE, encoding="utf-8") as f:
            cls.data = json.load(f)

    def engines(self):
        for make, models in self.data["makes"].items():
            for model in models:
                for engine in model["engines"]:
                    yield make, model, engine

    def test_about_source_and_license(self):
        for key in ("_about", "_source", "_license", "_verified"):
            self.assertTrue(self.data.get(key), key)

    def test_every_line_has_source_and_is_not_verified(self):
        # verified = true only after the user says it was confirmed on a car
        for make, model, e in self.engines():
            where = f"{make} {model['name']} {e.get('l')}"
            self.assertTrue(e.get("source"), where)
            self.assertIs(e.get("verified"), False, where)

    def test_values_are_sane(self):
        for make, model, e in self.engines():
            where = f"{make} {model['name']} {e}"
            self.assertTrue(Decimal("0.5") <= Decimal(e["l"]) <= Decimal(10), where)
            self.assertRegex(e["l"], r"^\d+\.\d$", where)
            self.assertIn(e["cyl"], range(1, 17), where)
            self.assertIn(e["fuel"], FUELS, where)
            self.assertNotEqual(e["fuel"], "", where)
            start, end = e.get("from", model["from"]), e.get("to", model["to"])
            self.assertGreaterEqual(start, model["from"], where)
            if model["to"] is not None:
                self.assertIsNotNone(end, where)
                self.assertLessEqual(end, model["to"], where)
            if end is not None:
                self.assertLessEqual(start, end, where)

    def test_models_from_2010(self):
        for make, models in self.data["makes"].items():
            names = [_norm(m["name"]) for m in models]
            self.assertEqual(len(names), len(set(names)), make)
            for m in models:
                self.assertGreaterEqual(m.get("to") or 9999, 2010, m["name"])
                self.assertTrue(m["engines"], m["name"])

    def test_makes_are_brands_of_the_app(self):
        with open(BRAND_INDEX, encoding="utf-8") as f:
            index = json.load(f)
        names = {_norm(b["en"]) for b in index["brands"]}
        for make in self.data["makes"]:
            self.assertIn(_norm(make), names, make)

    def test_many_brands(self):
        # Japanese, Korean, European and American brands, not one brand only
        makes = {_norm(m) for m in self.data["makes"]}
        for make in ("toyota", "nissan", "hyundai", "kia", "mercedesbenz", "bmw",
                     "landrover", "chevrolet", "ford", "mitsubishi"):
            self.assertIn(make, makes)

    def test_loaded_list(self):
        lst = gulf_list()
        self.assertIn("Patrol", lst.models_for("NISSAN", 2018))
        self.assertTrue(lst.engines_for("Hyundai", "Sonata", 2018))


if __name__ == "__main__":
    unittest.main()
