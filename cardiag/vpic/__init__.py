"""Offline VIN decoding with NHTSA's vPIC database.

vPIC (Product Information Catalog) is the database behind NHTSA's VIN
decoder. NHTSA publishes it for download as a "standalone" PostgreSQL dump.
`convert.py` turns that dump into one SQLite file, kept outside git in
%APPDATA%\\CarDiag (it is over 100 MB). `decoder.py` reads that file and
decodes a VIN the same way NHTSA's `spVinDecode` does, so the VIN never
leaves the computer.

vPIC is a US Government work and is in the public domain.
"""

from __future__ import annotations

import os
from pathlib import Path

DB_NAME = "vpic.sqlite"


def default_db_path() -> Path:
    """Where the vPIC SQLite file lives: next to the settings file, in
    %APPDATA%\\CarDiag (or CARDIAG_SETTINGS_DIR, used by the tests)."""
    folder = os.environ.get("CARDIAG_SETTINGS_DIR")
    if not folder:
        base = os.environ.get("APPDATA") or str(Path.home())
        folder = os.path.join(base, "CarDiag")
    return Path(folder) / DB_NAME
