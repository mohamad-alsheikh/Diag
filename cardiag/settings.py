"""User settings remembered between sessions (e.g. the interface language).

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

DEFAULTS = {"language": DEFAULT_LANGUAGE}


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
    return data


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
