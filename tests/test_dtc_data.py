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

    def test_obdex_code_has_arabic_text(self):
        text, status = dtc_mod.lookup("C0035", "ar")
        self.assertEqual(status, dtc_mod.KNOWN)
        self.assertEqual(text, load("ar", "obdex_generic.json")["C0035"])


def merged(lang: str) -> dict:
    out = {}
    for path in sorted((DTC_DIR / lang).glob("*.json")):
        with open(path, encoding="utf-8") as f:
            out.update({k: v for k, v in json.load(f).items() if not k.startswith("_")})
    return out


class ArabicTranslationTests(unittest.TestCase):
    """Every English code has an Arabic title that uses the glossary words."""

    @classmethod
    def setUpClass(cls):
        cls.en = merged("en")
        cls.ar = merged("ar")
        with open(DTC_DIR / "glossary_ar.json", encoding="utf-8") as f:
            glossary = json.load(f)
        cls.terms = {k: v["ar"] for k, v in glossary["terms"].items() if not k.startswith("_")}
        cls.latin = glossary["keep_latin"]
        cls.term_re = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(
            re.escape(t) for t in sorted(cls.terms, key=len, reverse=True))
            + r")(?![A-Za-z0-9])", re.I)
        cls.latin_re = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(
            re.escape(t) for t in sorted(cls.latin, key=len, reverse=True))
            + r")(?![A-Za-z0-9])")

    @staticmethod
    def norm(text: str) -> str:
        """Ignore diacritics, tatweel, hamza on alif and the article (ال)."""
        text = re.sub("[ً-ْـ]", "", text)
        text = re.sub(r"(?<![\w؀-ۿ])(?:وال|بال|فال|كال|لل|ال)(?=[؀-ۿ]{2,})",
                      "", text)
        return text.replace("أ", "ا").replace("إ", "ا")

    def test_glossary_entries_have_arabic(self):
        self.assertGreater(len(self.terms), 250)
        for term, ar in self.terms.items():
            self.assertTrue(ar.strip(), term)

    def test_every_english_code_has_arabic(self):
        self.assertGreater(len(self.en), 9500)
        self.assertEqual(sorted(set(self.en) - set(self.ar)), [])
        self.assertEqual(sorted(set(self.ar) - set(self.en)), [])

    def test_arabic_titles_use_glossary_terms(self):
        bad = []
        for code, english in self.en.items():
            arabic = self.ar[code]
            plain = self.norm(arabic)
            # "Circuit A Low" is checked like "Circuit Low": the letter only names
            # the circuit, so the title must still say جهد الدائرة منخفض.
            english = re.sub(r"(?<![A-Za-z])Circuit [A-Z0-9]{1,2} (?=[A-Z])", "Circuit ", english)
            lookup = {k.lower(): k for k in self.terms}
            for m in self.term_re.finditer(english):
                if m.group(1) in self.latin:
                    continue        # e.g. "AIR" stays in Latin letters
                term = lookup[m.group(1).lower()]
                if self.norm(self.terms[term]) not in plain and term not in arabic:
                    bad.append(f"{code}: {term!r} -> {self.terms[term]!r}")
            for m in self.latin_re.finditer(english):
                if m.group(1) not in arabic:
                    bad.append(f"{code}: keep {m.group(1)!r} in Latin letters")
            if re.search(r"\{\d\}|~", arabic):
                bad.append(f"{code}: unfilled placeholder")
        self.assertEqual(bad[:20], [], f"{len(bad)} titles break the glossary")

    def test_old_words_are_gone(self):
        # Words the first 162 Arabic titles used before the glossary.
        old = ["المجموعة", "الأسطوانة", "الخانق", "عمود المرفق", "ناقل الحركة",
               "المحول الحفاز", "تخطي إشعال", "فقدان الاتصال", "مجرى الوقود"]
        bad = [c for c, t in self.ar.items() if any(w in t for w in old)]
        self.assertEqual(bad, [])

    def test_live_data_and_module_names_use_glossary_words(self):
        # Live-data names (pid.*), OBD2 module names (ecu.*) and brand module
        # names sit next to the fault code titles, so they use the same words.
        with open(DTC_DIR / "glossary_ar.json", encoding="utf-8") as f:
            terms = json.load(f)["terms"]
        old = [v["old"] for k, v in terms.items()
               if not k.startswith("_") and v.get("old") and "..." not in v["old"]]
        root = DTC_DIR.parent.parent
        with open(root / "i18n" / "ar.json", encoding="utf-8") as f:
            names = {k: v for k, v in json.load(f).items() if k.startswith(("pid.", "ecu."))}
        for path in sorted((root / "data" / "brands").glob("*.json")):
            if path.stem == "index":          # the brand list, not a brand file
                continue
            with open(path, encoding="utf-8") as f:
                for module in json.load(f)["modules"]:
                    names[f"{path.stem}:{module['name']['en']}"] = module["name"]["ar"]
                    if "full" in module:            # the long name in the Auto scan List
                        names[f"{path.stem}:{module['full']['en']}"] = module["full"]["ar"]
        self.assertGreater(len(names), 50)
        bad = [f"{k}: {t}" for k, t in names.items() if any(w in t for w in old)]
        self.assertEqual(bad, [])

    def test_no_repeated_words(self):
        # e.g. "الدائرة الثانوية للكويل I - دائرة" or "موتور الدفع A A".
        repeated = [c for c, t in self.ar.items()
                    if re.search(r"(?<!\S)(\S+) \1(?!\S)", t)]
        self.assertEqual(repeated, [])
        twice = [c for c, t in self.ar.items()
                 if len(re.findall("دائرة", self.norm(t).replace("دائرة امان", ""))) > 1
                 and not self.en[c].count("Circuit") > 1]
        self.assertEqual(twice, [])

    def test_camshaft_park_lock_is_not_transmission_park(self):
        cam = [c for c, e in self.en.items() if "Camshaft Actuator Park Lock" in e]
        self.assertGreater(len(cam), 10)
        for code in cam:
            self.assertIn("قفل مشغل عمود الكامات (Park Lock)", self.ar[code])
            self.assertNotIn("وضع الركن", self.ar[code])
            self.assertNotIn("وضع P", self.ar[code])
