"""Web search for a fault code: builds the search text and the Google / YouTube link.

No window code here, so it can be tested. The VIN is only used to find the
make and the model year; the model and engine size come from the NHTSA lookup
(vehicle_ident). The VIN itself, and any other customer data, never goes into
the search text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlencode

from .obd import dtc as dtc_mod
from .vin import make_for_vin, valid_vin, year_from_vin  # noqa: F401 (used by tests)

# anything that looks like a VIN is never sent, even if it slips into a text
VIN_LIKE = re.compile(r"(?<![A-Za-z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])", re.I)

GOOGLE = "google"
YOUTUBE = "youtube"
SEARCH_SITES = (GOOGLE, YOUTUBE)


@dataclass(frozen=True)
class Vehicle:
    """What may be said about the car in a search: never the VIN."""
    make: str | None = None
    model: str | None = None
    year: int | None = None
    engine: str | None = None          # engine size, e.g. "2.5L"

    @property
    def known(self) -> bool:
        return bool(self.make)


def make_from_vin(vin: str | None) -> str | None:
    """English make name from the VIN's WMI (see brand index), or None when the
    WMI is unknown or shared by several makes."""
    make = make_for_vin(vin)
    if make is None or make.shared:
        return None
    return make.name("en")


def brand_make(brand) -> str | None:
    """First make of a brand file, e.g. "Toyota" for "Toyota / Lexus"."""
    if brand is None:
        return None
    return brand.name("en").split("/")[0].strip() or None


def vehicle_for_search(vin: str | None = None, brand=None, ident=None) -> Vehicle:
    """Make and model year from the VIN; the brand file gives the make when
    the VIN does not (module codes are read with that brand's data). ident is
    what NHTSA knows about this VIN (vehicle_ident.VehicleIdent): it adds the
    model and the engine size."""
    if ident is not None and ident.vin != vin:
        ident = None
    make = make_from_vin(vin) or brand_make(brand)
    if make is None and ident is not None and ident.make:
        make = ident.make.title()
    year = year_from_vin(vin) if make else None
    if ident is None or make is None:
        return Vehicle(make=make, year=year)
    return Vehicle(make=make, model=ident.model, year=ident.year or year,
                   engine=ident.displacement_text)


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
        parts = [code, vehicle.make, vehicle.model, str(vehicle.year) if vehicle.year else None,
                 vehicle.engine]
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
