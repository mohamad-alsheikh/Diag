"""User settings remembered between sessions: the interface language, the
text size, the units, the web search language, the live data interval and
the report folder (the Settings window, gui/settings_dialog.py).

Stored as JSON in %APPDATA%\\CarDiag\\settings.json. The folder can be changed
with the CARDIAG_SETTINGS_DIR environment variable (used by the tests).
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .i18n import DEFAULT_LANGUAGE, LANGUAGES

log = logging.getLogger("cardiag.settings")

# the text size: a factor on every font (Tk's own scaling of point sizes)
FONT_SIZES = {"small": 0.9, "normal": 1.0, "large": 1.15}
# the units the window shows; the car always reports km, km/h, °C and kPa
UNIT_CHOICES = {"distance": ("km", "mi"), "temperature": ("C", "F"),
                "pressure": ("kPa", "psi")}
SEARCH_LANGS = ("en", "ar")

DEFAULTS = {"language": DEFAULT_LANGUAGE, "font_size": "normal", "distance": "km",
            "temperature": "C", "pressure": "kPa", "search_lang": "en"}


def settings_path() -> Path:
    folder = os.environ.get("CARDIAG_SETTINGS_DIR")
    if not folder:
        base = os.environ.get("APPDATA") or str(Path.home())
        folder = os.path.join(base, "CarDiag")
    return Path(folder) / "settings.json"


def load_settings() -> dict:
    data = dict(DEFAULTS)
    path = settings_path()
    try:
        with open(path, encoding="utf-8") as f:
            stored = json.load(f)
        if isinstance(stored, dict):
            data.update(stored)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        log.warning("Could not read settings %s: %s", path, e)
    if data.get("language") not in LANGUAGES:
        data["language"] = DEFAULT_LANGUAGE
    if data.get("font_size") not in FONT_SIZES:
        data["font_size"] = DEFAULTS["font_size"]
    for key, choices in UNIT_CHOICES.items():
        if data.get(key) not in choices:
            data[key] = DEFAULTS[key]
    if data.get("search_lang") not in SEARCH_LANGS:
        data["search_lang"] = DEFAULTS["search_lang"]
    return data


def font_factor(data: dict) -> float:
    return FONT_SIZES.get(data.get("font_size"), 1.0)


def save_settings(data: dict) -> None:
    path = settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError as e:
        log.warning("Could not save settings %s: %s", path, e)
