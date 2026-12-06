"""PDF dependencies must be pure Python: Windows Application Control on the
target laptop blocks compiled files (.pyd / .dll) in them."""

import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def requirement_lines() -> list[str]:
    with open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip() and not line.startswith("#")]


class PurePythonDependencyTests(unittest.TestCase):
    def test_fonttools_pinned_to_pure_python_wheel(self):
        lines = [l for l in requirement_lines() if l.lower().startswith("fonttools")]
        self.assertEqual(len(lines), 1)
        self.assertIn("-py3-none-any.whl", lines[0])
        self.assertIn("#sha256=", lines[0])

    def test_python_bidi_stays_at_0_4_2(self):
        self.assertIn("python-bidi==0.4.2", requirement_lines())

    def test_installed_fonttools_has_no_compiled_files(self):
        spec = importlib.util.find_spec("fontTools")
        self.assertIsNotNone(spec, "fontTools is not installed")
        folder = os.path.dirname(spec.origin)
        compiled = [os.path.join(d, f) for d, _, files in os.walk(folder)
                    for f in files if f.endswith((".pyd", ".dll"))]
        self.assertEqual(compiled, [],
                         "fontTools has compiled files; run: "
                         "py -3.12-32 -m pip install -r requirements.txt")
