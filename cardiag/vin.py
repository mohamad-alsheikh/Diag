"""VIN checks: typed VINs, make and model year from the VIN, and whether the
car matches the brand picked on the first screen.

The make comes from the WMI (the first 3 VIN characters) listed in
cardiag/data/brands/index.json. Brands of one family (e.g. Toyota and Lexus)
count as a match. A VIN whose WMI is not listed gives UNKNOWN: it is never
treated as a wrong brand. No window code here, so it can be tested.
"""

from __future__ import annotations

import re
from datetime import date

from .brand_index import BrandEntry, load_all_makes, load_brand_index, normalize

VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
VIN_LEN = 17

# VIN position 10 (ISO 3779). Letters A-Y are 2010-2030 here (the tool is for
# cars from about 2010 on); digits 1-9 are 2001-2009.
YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY"

# Results of brand_check()
MATCH = "match"            # the VIN's make is the chosen brand (or its family)
MISMATCH = "mismatch"      # the VIN belongs to a make of another family
UNKNOWN = "unknown"        # the VIN's WMI is not in our list
NO_BRAND = "no_brand"      # Generic OBD2 was chosen: nothing to compare


def normalize_vin(text: str | None) -> str:
    """Upper case, without spaces or dashes people type between groups."""
    return re.sub(r"[\s\-]+", "", text or "").upper()


def vin_error(text: str | None) -> str | None:
    """Why a typed VIN is not valid (a translation key), or None if it is.
    The key may use {count}: the number of characters typed."""
    vin = normalize_vin(text)
    if not vin:
        return "vin.err_empty"
    if any(c in "IOQ" for c in vin):
        return "vin.err_ioq"
    if not (vin.isascii() and vin.isalnum()):
        return "vin.err_chars"
    if len(vin) != VIN_LEN:
        return "vin.err_length"
    return None


def valid_vin(vin: str | None) -> bool:
    return bool(vin) and bool(VIN_RE.match(vin.strip().upper()))


def year_from_vin(vin: str | None, today: date | None = None) -> int | None:
    """Model year from VIN position 10, or None if it is not a known year code
    or would be later than next year."""
    if not valid_vin(vin):
        return None
    c = vin.strip().upper()[9]
    if c in YEAR_CODES:
        year = 2010 + YEAR_CODES.index(c)
    elif c in "123456789":
        year = 2000 + int(c)
    else:
        return None
    return year if year <= (today or date.today()).year + 1 else None


def make_for_vin(vin: str | None, makes=None) -> BrandEntry | None:
    """The make whose full 3-character WMI matches the VIN."""
    if not valid_vin(vin):
        return None
    vin = vin.strip().upper()
    makes = load_all_makes() if makes is None else makes
    for make in makes:
        if vin[:3] in make.wmi:
            return make
    return None


def detect_brand(vin: str | None, known_make: str | None = None,
                 makes=None, tiles=None) -> BrandEntry | None:
    """The brand tile of a car, from its VIN alone (Auto Detect), or None.

    The WMI decides. Only when it is not listed, or several makes share it
    (Chrysler, Dodge, Jeep and RAM), known_make is used: the make from the
    NHTSA database or from the technician. A make without a tile (e.g. Skoda)
    gives None: the car then opens in generic OBD2 mode."""
    if not valid_vin(vin):
        return None
    tiles = load_brand_index() if tiles is None else tiles
    make = make_for_vin(vin, makes)
    if make is not None and not make.shared:
        return next((t for t in tiles if t.key == make.key), None)
    name = normalize(known_make or "")
    found = next((t for t in tiles if name and name in t.search_keys), None)
    if found is not None and make is not None and found.group != make.group:
        return None
    return found


def brand_check(vin: str | None, choice: BrandEntry | None, makes=None) -> str:
    """Compare the VIN with the chosen brand: MATCH, MISMATCH, UNKNOWN or
    NO_BRAND (Generic OBD2 was chosen)."""
    if choice is None:
        return NO_BRAND
    make = make_for_vin(vin, makes)
    if make is None:
        return UNKNOWN
    return MATCH if make.group == choice.group else MISMATCH
