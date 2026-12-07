"""Fault code data files: format, provenance and how OBDex codes are looked up."""

import json
import re
import unittest
from pathlib import Path

from cardiag.obd import dtc as dtc_mod

DTC_DIR = Path(dtc_mod.DATA_DIR)
CODE = re.compile(r"^[PCBU][0-3][0-9A-F]{3}$")


def load(lang: str, name: str) -> dict:
    with open(DTC_DIR / lang / name, encoding="utf-8") as f:
        return json.load(f)


class DtcFileFormatTests(unittest.TestCase):
    def test_every_file_has_valid_codes_and_texts(self):
        for path in sorted(DTC_DIR.glob("*/*.json")):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            for key, value in data.items():
                if key.startswith("_"):
                    continue
                self.assertRegex(key, CODE, f"{path.name}: bad code {key!r}")
                self.assertIsInstance(value, str, f"{path.name}: {key}")
                self.assertTrue(value.strip(), f"{path.name}: {key} has no text")


class ObdexDataTests(unittest.TestCase):
    def setUp(self):
        self.obdex = load("en", "obdex_generic.json")
        self.ours = load("en", "generic_sae.json")
        self.codes = {k for k in self.obdex if not k.startswith("_")}

    def test_source_and_licence_recorded(self):
        self.assertIn("github.com/foerbsnavi/OBDex", self.obdex["_source"])
        self.assertIn("CC0-1.0", self.obdex["_license"])

    def test_generic_codes_only(self):
        self.assertGreater(len(self.codes), 9000)
        self.assertFalse([c for c in self.codes if dtc_mod.is_manufacturer_specific(c)])

    def test_our_own_codes_are_not_overwritten(self):
        self.assertFalse(self.codes & set(self.ours))
        self.assertEqual(dtc_mod.lookup("P0171")[0], self.ours["P0171"])

    def test_obdex_code_is_found_in_english(self):
        self.assertEqual(dtc_mod.lookup("C0035", "en"),
                         ("Right Front Wheel Speed Sensor Supply", dtc_mod.KNOWN))
        self.assertEqual(dtc_mod.lookup("B0001-12", "en")[0], self.obdex["B0001"])

    def test_obdex_code_in_arabic_is_english_only(self):
        text, status = dtc_mod.lookup("C0035", "ar")
        self.assertEqual(status, dtc_mod.ENGLISH_ONLY)
        self.assertEqual(text, self.obdex["C0035"])
