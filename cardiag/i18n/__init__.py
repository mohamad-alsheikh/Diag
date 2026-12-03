"""Translations (Arabic / English) and right-to-left text helpers.

All text the user sees lives in cardiag/i18n/<language>.json, never in the
code. Keys are dotted names such as "codes.read". A missing key falls back to
English, then to the key itself, so a forgotten translation is visible but
never crashes the program.

No tkinter here: this module is tested on its own.
"""

from __future__ import annotations

import json
import re
import textwrap
from functools import lru_cache
from pathlib import Path

I18N_DIR = Path(__file__).resolve().parent
LANGUAGES = {"ar": "العربية", "en": "English"}
DEFAULT_LANGUAGE = "ar"
RTL_LANGUAGES = {"ar"}

# Unicode "right-to-left embedding" ... "pop directional formatting".
# Windows draws a Tk string left-to-right unless told otherwise; wrapping each
# line in these two invisible characters makes it lay the line out right-to-left
# (checked visually on Windows 11: labels, tables and the graph canvas).
RLE = "‫"
PDF = "‬"


@lru_cache(maxsize=None)
def load_strings(lang: str) -> dict[str, str]:
    path = I18N_DIR / f"{lang}.json"
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return {k: v for k, v in data.items() if not k.startswith("_")}


def has_arabic(text: str) -> bool:
    return any("؀" <= ch <= "ۿ" or "ݐ" <= ch <= "ݿ" or
               "ﭐ" <= ch <= "﷿" or "ﹰ" <= ch <= "﻿" for ch in text)


LRE = "‪"
_LTR_RUN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 .,:/\\\-+_#°]*[A-Za-z0-9])?")


def rtl_marks(text: str) -> str:
    """Prepare text for a right-to-left window, line by line.

    Lines with Arabic are wrapped in RLE/PDF so Windows lays them out
    right-to-left, and Latin / number runs inside them ('73 °C', 'OBD2') are
    kept as left-to-right blocks. Lines with no Arabic (module names such as
    'ECM EngineControl [7E8]', codes, numbers like '-1.6') are wrapped in
    LRE/PDF so their brackets and minus signs stay in place."""
    if not text:
        return text
    return "\n".join(RLE + protect_ltr_runs(line) + PDF if has_arabic(line)
                     else LRE + line + PDF if line.strip() else line
                     for line in text.split("\n"))


def protect_ltr_runs(text: str) -> str:
    """Mark runs of Latin letters / digits (e.g. 'CarDiag 0.1.0', '2026-12-03 14:05')
    as left-to-right blocks inside an Arabic line, so they are not reordered."""
    return _LTR_RUN.sub(lambda m: LRE + m.group(0) + PDF, text)


def strip_marks(text: str) -> str:
    return text.replace(RLE, "").replace(LRE, "").replace(PDF, "")


def wrap_text(text: str, width: int) -> str:
    """Break long paragraphs into lines of at most 'width' characters.

    Tk's own automatic wrapping loses the right-to-left setting on the second
    line, so long texts are broken here and every line is marked separately.
    """
    out = []
    for para in text.split("\n"):
        if not para.strip():
            out.append("")
            continue
        indent = len(para) - len(para.lstrip(" "))
        prefix = para[:indent]
        bullet = ""
        body = para[indent:]
        if body[:2] in ("• ", "- "):
            bullet, body = body[:2], body[2:]
        lines = textwrap.wrap(body, width=max(10, width - indent - len(bullet)),
                              break_long_words=False, break_on_hyphens=False) or [""]
        out.append(prefix + bullet + lines[0])
        out.extend(prefix + " " * len(bullet) + ln for ln in lines[1:])
    return "\n".join(out)


class Translator:
    def __init__(self, lang: str = DEFAULT_LANGUAGE):
        if lang not in LANGUAGES:
            lang = DEFAULT_LANGUAGE
        self.lang = lang
        self._strings = load_strings(lang)
        self._fallback = load_strings("en")

    @property
    def rtl(self) -> bool:
        return self.lang in RTL_LANGUAGES

    def has(self, key: str) -> bool:
        return key in self._strings

    def raw(self, key: str, **kwargs) -> str:
        """Translated text without any direction marks (for PDFs, tests, logs)."""
        text = self._strings.get(key)
        if text is None:
            text = self._fallback.get(key, key)
        if kwargs:
            try:
                text = text.format(**kwargs)
            except (KeyError, IndexError, ValueError):
                pass
        return text

    def __call__(self, key: str, **kwargs) -> str:
        return self.raw(key, **kwargs)

    def ui(self, text: str, width: int | None = None) -> str:
        """Prepare any text (translated or not) for display in the window."""
        if width:
            text = wrap_text(text, width)
        return rtl_marks(text) if self.rtl else text
