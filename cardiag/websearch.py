"""Web search for a fault code: builds the search text and the Google / YouTube link.

No window code here, so it can be tested. The VIN is only used to find the
make and the model year. The VIN itself, and any other customer data, never
goes into the search text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from .obd import dtc as dtc_mod

VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
# anything that looks like a VIN is never sent, even if it slips into a text
VIN_LIKE = re.compile(r"(?<![A-Za-z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])", re.I)

# World manufacturer identifier (first VIN characters) -> make. Only makes whose
# codes are well known are listed; any other VIN gives "make unknown".
# Source: SAE J1044 / ISO 3780 WMI assignments as published by the makers.
WMI_MAKES = {
    "JTH": "Lexus", "JTJ": "Lexus", "2T2": "Lexus", "58A": "Lexus",
    "JT": "Toyota", "4T1": "Toyota", "4T3": "Toyota", "4T4": "Toyota",
    "5TB": "Toyota", "5TD": "Toyota", "5TE": "Toyota", "5TF": "Toyota",
    "2T1": "Toyota", "2T3": "Toyota", "MR0": "Toyota", "MHF": "Toyota",
    "SB1": "Toyota", "VNK": "Toyota", "NMT": "Toyota", "6T1": "Toyota",
    "AHT": "Toyota",
}

# VIN position 10 (ISO 3779). Letters A-Y are 2010-2030 here (the tool is for
# cars from about 2010 on); digits 1-9 are 2001-2009.
YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY"

GOOGLE = "google"
YOUTUBE = "youtube"
SEARCH_SITES = (GOOGLE, YOUTUBE)


@dataclass(frozen=True)
class Vehicle:
    """What may be said about the car in a search: never the VIN."""
    make: str | None = None
    model: str | None = None
    year: int | None = None

    @property
    def known(self) -> bool:
        return bool(self.make)


def valid_vin(vin: str | None) -> bool:
    return bool(vin) and bool(VIN_RE.match(vin.strip().upper()))


def make_from_vin(vin: str | None) -> str | None:
    if not valid_vin(vin):
        return None
    vin = vin.strip().upper()
    return WMI_MAKES.get(vin[:3]) or WMI_MAKES.get(vin[:2])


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


def brand_make(brand) -> str | None:
    """First make of a brand file, e.g. "Toyota" for "Toyota / Lexus"."""
    if brand is None:
        return None
    return brand.name("en").split("/")[0].strip() or None


def vehicle_for_search(vin: str | None = None, brand=None) -> Vehicle:
    """Make and model year from the VIN; the brand file gives the make when
    the VIN does not (module codes are read with that brand's data)."""
    make = make_from_vin(vin) or brand_make(brand)
    year = year_from_vin(vin) if make else None
    return Vehicle(make=make, year=year)


def base_code(code: str) -> str:
    """P0171 -> P0171, C1241-1F -> C1241 (the failure type is left out)."""
    return code.strip().upper().split("-")[0]


def _clean(text: str) -> str:
    text = VIN_LIKE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def search_query(code: str, vehicle: Vehicle | None = None, lang: str = "en") -> str:
    """'P0171 Toyota Camry 2015' when the car is known, else the code and its
    title ('P0171 System Too Lean Bank 1'). lang 'ar' searches in Arabic."""
    code = base_code(code)
    vehicle = vehicle or Vehicle()
    if vehicle.known:
        parts = [code, vehicle.make, vehicle.model, str(vehicle.year) if vehicle.year else None]
        if lang == "ar":
            parts.append("عطل")
    else:
        title, status = dtc_mod.lookup(code, lang)
        if status not in (dtc_mod.KNOWN, dtc_mod.ENGLISH_ONLY):
            title = None
        parts = [code, title]
    return _clean(" ".join(p for p in parts if p))


def search_url(site: str, query: str, lang: str = "en") -> str:
    if site == GOOGLE:
        base, params = "https://www.google.com/search", {"q": query}
    elif site == YOUTUBE:
        base, params = "https://www.youtube.com/results", {"search_query": query}
    else:
        raise ValueError(f"unknown search site: {site}")
    params["hl"] = "ar" if lang == "ar" else "en"
    return f"{base}?{urlencode(params)}"
