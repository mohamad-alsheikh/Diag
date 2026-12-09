"""Translations, right-to-left helpers and saved settings (no window needed)."""

import json
import ast
import os
import re
import string
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cardiag.i18n import (LRE, PDF, RLE, Translator, has_arabic, load_strings, protect_ltr_runs,
                          rtl_marks, strip_marks, wrap_text)
from cardiag.obd.client import PROTOCOLS
from cardiag.obd.pids import PIDS
from cardiag.settings import load_settings, save_settings

ROOT = Path(__file__).resolve().parent.parent
PREFIXES = ("app|lang|bar|device|tab|vehicle|mil|ecu|kind|codes|live|log|status|dialog|"
            "battery|interval|clear|report|errors|unit|modules|search|home|session|summary|connect|vin|"
            "menu|autoscan|action|erase|header|footer|unitpage|ident|gearbox|settings")
KEY_IN_CODE = re.compile(r"""["']((?:%s)\.[a-z0-9_.]*[a-z0-9_])["']""" % PREFIXES)


def placeholders(text):
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


class TranslationFileTests(unittest.TestCase):
    def setUp(self):
        self.en = load_strings("en")
        self.ar = load_strings("ar")

    def test_same_keys_in_both_languages(self):
        self.assertEqual(set(self.en) - set(self.ar), set(), "missing in ar.json")
        self.assertEqual(set(self.ar) - set(self.en), set(), "missing in en.json")

    def test_placeholders_match(self):
        for key, text in self.en.items():
            self.assertEqual(placeholders(text), placeholders(self.ar[key]), key)

    def test_no_empty_texts(self):
        for lang, table in (("en", self.en), ("ar", self.ar)):
            for key, text in table.items():
                self.assertTrue(text.strip(), f"{lang}:{key} is empty")

    def test_arabic_file_is_arabic(self):
        for key in ("app.title", "codes.read", "clear.intro", "report.title_generic"):
            self.assertTrue(has_arabic(self.ar[key]), key)

    def test_every_key_used_in_code_exists(self):
        missing = []
        for path in (ROOT / "cardiag").rglob("*.py"):
            for key in KEY_IN_CODE.findall(path.read_text(encoding="utf-8")):
                if key.endswith(".json"):          # a file name such as settings.json
                    continue
                if key not in self.en:
                    missing.append(f"{path.name}: {key}")
        self.assertEqual(missing, [])

    def test_dynamic_keys_exist(self):
        for kind in ("Stored", "Pending", "Permanent"):
            for prefix in ("codes.group_title.", "codes.group_help.", "kind."):
                self.assertIn(prefix + kind, self.en)
        for field in ("vin", "protocol", "battery", "mil", "interface"):
            self.assertIn(f"vehicle.{field}", self.en)
        for role in ("engine", "transmission", "hybrid", "generic"):
            self.assertIn(f"ecu.{role}", self.en)

    def test_every_pid_has_a_name(self):
        for pid in PIDS:
            self.assertIn(f"pid.{pid:02X}", self.en)

    def test_no_hardcoded_ui_text_in_gui_code(self):
        """Catch literal UI strings in both English and Arabic, not only Arabic."""
        ui_calls = {"Label", "Button", "Checkbutton", "Radiobutton", "showinfo",
                    "showwarning", "showerror", "askyesno", "askokcancel"}

        def dotted_name(node):
            if isinstance(node, ast.Attribute):
                return node.attr
            if isinstance(node, ast.Name):
                return node.id
            return ""

        def literals(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return [node.value]
            if isinstance(node, (ast.List, ast.Tuple)):
                return [s for item in node.elts for s in literals(item)]
            return []

        def displayed_literals(node):
            styles = {"intro", "normal", "heading", "item", "warning"}
            if isinstance(node, (ast.List, ast.Tuple)):
                values = []
                for item in node.elts:
                    if (isinstance(item, (ast.List, ast.Tuple)) and len(item.elts) == 2
                            and isinstance(item.elts[0], ast.Constant)
                            and item.elts[0].value in styles):
                        values.extend(displayed_literals(item.elts[1]))
                    else:
                        values.extend(displayed_literals(item))
                return values
            return literals(node)

        found = []
        gui = ROOT / "cardiag" / "gui"
        for path in gui.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = dotted_name(node.func)
                if name in ui_calls or name == "configure":
                    for kw in node.keywords:
                        if kw.arg in ("text", "title", "message"):
                            found.extend((path.name, node.lineno, s) for s in literals(kw.value)
                                         if s.strip())
                if name in ("message", "ask", "ask_yes_no") and len(node.args) > 3:
                    for arg in node.args[2:4]:
                        found.extend((path.name, node.lineno, s) for s in displayed_literals(arg)
                                     if s.strip())
                    if name == "ask" and len(node.args) > 4:
                        buttons = node.args[4]
                        if isinstance(buttons, (ast.List, ast.Tuple)):
                            for pair in buttons.elts:
                                if isinstance(pair, (ast.List, ast.Tuple)) and len(pair.elts) > 1:
                                    found.extend((path.name, node.lineno, s)
                                                 for s in literals(pair.elts[1]) if s.strip())
                if name in ("_set_status", "U", "ui") and node.args:
                    found.extend((path.name, node.lineno, s) for s in literals(node.args[0])
                                 if s.strip())
        self.assertEqual(found, [], "Hardcoded UI strings: %r" % (found,))

    def test_protocol_choices_are_technical_identifiers(self):
        for protocol in PROTOCOLS:
            self.assertRegex(protocol.label, r"^CAN (11|29)-bit [0-9]+ kbit/s$")
        self.assertEqual(self.en["bar.protocol"], "Protocol:")
        self.assertEqual(self.ar["bar.protocol"], "البروتوكول:")


class TranslatorTests(unittest.TestCase):
    def test_language_names_remain_as_intended(self):
        from cardiag.i18n import LANGUAGES
        self.assertEqual(LANGUAGES, {"ar": "العربية", "en": "English"})

    def test_default_is_arabic_and_rtl(self):
        tr = Translator()
        self.assertEqual(tr.lang, "ar")
        self.assertTrue(tr.rtl)
        self.assertFalse(Translator("en").rtl)

    def test_unknown_language_falls_back_to_arabic(self):
        self.assertEqual(Translator("xx").lang, "ar")

    def test_format_and_missing_key(self):
        tr = Translator("en")
        self.assertEqual(tr("status.codes_read", count=3), "Fault codes read: 3")
        self.assertEqual(tr("no.such.key"), "no.such.key")

    def test_missing_arabic_key_uses_english(self):
        tr = Translator("ar")
        with patch.dict(tr._strings, {}, clear=True):
            self.assertEqual(tr("codes.read"), load_strings("en")["codes.read"])

    def test_ui_marks_only_in_arabic(self):
        self.assertEqual(Translator("en").ui("Read codes"), "Read codes")
        out = Translator("ar").ui("قراءة")
        self.assertTrue(out.startswith(RLE) and out.endswith(PDF))


class RtlHelperTests(unittest.TestCase):
    def test_arabic_lines_are_rtl_and_others_ltr(self):
        out = rtl_marks("رموز\nECM [7E8]\n\n-1.6").split("\n")
        self.assertEqual(out[0], RLE + "رموز" + PDF)
        self.assertEqual(out[1], LRE + "ECM [7E8]" + PDF)
        self.assertEqual(out[2], "")
        self.assertEqual(out[3], LRE + "-1.6" + PDF)

    def test_number_and_unit_kept_together(self):
        self.assertEqual(protect_ltr_runs("الحرارة: 73 °C"), "الحرارة: " + LRE + "73 °C" + PDF)
        self.assertEqual(protect_ltr_runs("أنشئ بواسطة CarDiag 0.1.0."),
                         "أنشئ بواسطة " + LRE + "CarDiag 0.1.0" + PDF + ".")

    def test_strip_marks(self):
        self.assertEqual(strip_marks(rtl_marks("رمز 7E8\nP0301")), "رمز 7E8\nP0301")

    def test_wrap_keeps_bullets_and_width(self):
        text = "• " + "كلمة " * 30
        lines = wrap_text(text, 30).split("\n")
        self.assertGreater(len(lines), 1)
        self.assertTrue(lines[0].startswith("• "))
        self.assertTrue(all(ln.startswith("  ") for ln in lines[1:]))
        self.assertTrue(all(len(ln) <= 30 for ln in lines))

    def test_wrap_keeps_paragraphs(self):
        self.assertEqual(wrap_text("a\n\nb", 20), "a\n\nb")


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"CARDIAG_SETTINGS_DIR": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_default_language_is_arabic(self):
        self.assertEqual(load_settings()["language"], "ar")

    def test_language_is_remembered(self):
        s = load_settings()
        s["language"] = "en"
        save_settings(s)
        self.assertEqual(load_settings()["language"], "en")

    def test_broken_or_invalid_file_is_ignored(self):
        path = Path(self.tmp.name) / "settings.json"
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(load_settings()["language"], "ar")
        path.write_text(json.dumps({"language": "zz"}), encoding="utf-8")
        self.assertEqual(load_settings()["language"], "ar")


if __name__ == "__main__":
    unittest.main()
