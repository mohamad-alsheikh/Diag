"""What the VIN tells us about the car beyond make and year: model, engine,
body and so on, and where that came from.

Two sources today: NHTSA's vPIC database on this computer (see cardiag/vpic),
and the technician, who picks or types the model and engine when NHTSA does
not know the car (a European or Gulf car, say). The VIN does not leave the
computer. What the technician enters is kept for this session only, never
saved to disk. Later sources (NHTSA on the internet, our own estimate from
the car's data) will give the same VehicleIdent with another `source`. No
window code here, so it can be tested.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from .vpic.decoder import VpicDecoder, VpicResult, VpicUnavailable

log = logging.getLogger("cardiag.vehicle_ident")

# where the information came from
SRC_LOCAL = "local"          # NHTSA vPIC database on this computer
SRC_TECH = "tech"            # typed or picked by the technician

# state of the lookup, for step 2
PENDING = "pending"          # running
FOUND = "found"              # NHTSA knows the car
NOT_FOUND = "not_found"      # the VIN is not in the database
NO_DATABASE = "no_database"  # the vPIC file is not installed (or is broken)
TECH = "tech"                # shown instead when the technician entered it


@dataclass(frozen=True)
class VehicleIdent:
    vin: str
    source: str
    make: str | None = None
    model: str | None = None
    year: int | None = None
    trim: str | None = None
    series: str | None = None
    body: str | None = None
    drive: str | None = None
    engine_model: str | None = None
    displacement_l: str | None = None
    cylinders: int | None = None
    fuel: str | None = None
    electrification: str | None = None
    transmission: str | None = None
    plant_country: str | None = None

    @property
    def displacement_text(self) -> str | None:
        """'2.5L' (one decimal at least, as on the car's badges)."""
        try:
            litres = float(self.displacement_l)
        except (TypeError, ValueError):
            return None
        if litres <= 0:
            return None
        text = ("%.2f" % litres).rstrip("0")
        return (text + "0" if text.endswith(".") else text) + "L"

    @property
    def hybrid(self) -> bool:
        return "HEV" in (self.electrification or "")

    @property
    def electric(self) -> bool:
        return (self.electrification or "").startswith(("BEV", "FCEV"))

    @property
    def diesel(self) -> bool:
        return "diesel" in (self.fuel or "").lower()

    @property
    def fuel_key(self) -> str:
        """One of FUELS ("" when unknown), for the fuel list in the window."""
        if self.electric:
            return "electric"
        if self.hybrid:
            return "hybrid"
        if self.diesel:
            return "diesel"
        if "gasoline" in (self.fuel or "").lower():
            return "gasoline"
        return ""


@dataclass(frozen=True)
class IdentResult:
    status: str                         # FOUND / NOT_FOUND / NO_DATABASE
    ident: VehicleIdent | None = None


def _int(text: str | None) -> int | None:
    try:
        return int(text) if text else None
    except ValueError:
        return None


def from_vpic(result: VpicResult, source: str = SRC_LOCAL) -> VehicleIdent | None:
    """The fields we use, or None when NHTSA does not know the car. Knowing
    the make alone (from the first three VIN characters) is not enough: then
    the technician is asked for the model and engine."""
    if not result.decoded or not result.value("Model"):
        return None
    v = result.value
    return VehicleIdent(
        vin=result.vin, source=source, make=v("Make"), model=v("Model"),
        year=_int(v("ModelYear")), trim=v("Trim"), series=v("Series"),
        body=v("BodyClass"), drive=v("DriveType"), engine_model=v("EngineModel"),
        displacement_l=v("DisplacementL"), cylinders=_int(v("EngineCylinders")),
        fuel=v("FuelTypePrimary"), electrification=v("ElectrificationLevel"),
        transmission=v("TransmissionStyle"), plant_country=v("PlantCountry"))


def identify_offline(vin: str, path=None) -> IdentResult:
    """Look the VIN up in the vPIC file on this computer. Never raises: a
    missing or broken file gives NO_DATABASE."""
    try:
        decoder = VpicDecoder(path)
    except VpicUnavailable:
        return IdentResult(NO_DATABASE)
    try:
        ident = from_vpic(decoder.decode(vin), SRC_LOCAL)
    except (sqlite3.Error, ValueError, KeyError, IndexError):
        log.exception("Offline VIN lookup failed")
        return IdentResult(NO_DATABASE)
    finally:
        decoder.close()
    return IdentResult(FOUND, ident) if ident else IdentResult(NOT_FOUND)


# ---------------------------------------------------------------------------
# What the technician enters (the "Model and engine" window)
# ---------------------------------------------------------------------------

# fuel choices in the window -> (fuel, electrification) in NHTSA's words
FUELS = {"": (None, None), "gasoline": ("Gasoline", None),
         "diesel": ("Diesel", None),
         "hybrid": ("Gasoline", "HEV (Hybrid Electric Vehicle)"),
         "electric": ("Electric", "BEV (Battery Electric Vehicle)")}
TEXT_LIMIT = 40
FORM_FIELDS = ("make", "model", "year", "size", "cylinders", "engine_code", "fuel")


def form_values(ident: VehicleIdent | None, make: str | None,
                year: int | None) -> dict[str, str]:
    """What the window starts with: the values in use, else make and year
    from the VIN."""
    if ident is None:
        return {"make": make or "", "model": "", "year": str(year or ""),
                "size": "", "cylinders": "", "engine_code": "", "fuel": ""}
    size = ident.displacement_text
    return {"make": ident.make or make or "", "model": ident.model or "",
            "year": str(ident.year or year or ""),
            "size": size[:-1] if size else "",
            "cylinders": str(ident.cylinders or ""),
            "engine_code": ident.engine_model or "", "fuel": ident.fuel_key}


def _plain(text: str) -> str:
    """Arabic-Indic digits and the Arabic decimal comma as ASCII."""
    table = {ord(a): str(i) for i, a in enumerate("٠١٢٣٤٥٦٧٨٩")}
    table.update({ord(a): str(i) for i, a in enumerate("۰۱۲۳۴۵۶۷۸۹")})
    table.update({ord("٫"): ".", ord(","): ".", ord("،"): "."})
    return (text or "").translate(table).strip()


def tech_ident(vin: str, form: dict[str, str],
               today: date | None = None) -> tuple[VehicleIdent | None, dict[str, str]]:
    """Check the window's values. Returns (ident, {}) when they are fine,
    (None, {}) when nothing was entered (the entry is removed), or
    (None, {field: message key}) when a value is wrong. Every field is
    optional."""
    today = today or date.today()
    errors: dict[str, str] = {}
    text = {k: " ".join((form.get(k) or "").split())[:TEXT_LIMIT] for k in FORM_FIELDS}

    year = None
    if text["year"]:
        try:
            year = int(_plain(text["year"]))
        except ValueError:
            year = 0
        if not 1980 <= year <= today.year + 1:
            errors["year"] = "ident.err_year"

    size = None
    if text["size"]:
        raw = _plain(text["size"]).rstrip("Ll").strip()
        try:
            value = Decimal(raw)
        except (InvalidOperation, ValueError):
            value = Decimal(0)
        if not Decimal("0.5") <= value <= Decimal(10):
            errors["size"] = "ident.err_size"
        else:
            size = "%.1f" % value if value == value.quantize(Decimal("0.1")) else str(value)

    cylinders = None
    if text["cylinders"]:
        try:
            cylinders = int(_plain(text["cylinders"]))
        except ValueError:
            cylinders = 0
        if not 1 <= cylinders <= 16:
            errors["cylinders"] = "ident.err_cylinders"

    if errors:
        return None, errors
    fuel, electrification = FUELS.get(text["fuel"], (None, None))
    if not (text["model"] or size or cylinders or text["engine_code"] or fuel):
        return None, {}
    return VehicleIdent(vin=vin, source=SRC_TECH, make=text["make"] or None,
                        model=text["model"] or None, year=year,
                        engine_model=text["engine_code"] or None,
                        displacement_l=size, cylinders=cylinders, fuel=fuel,
                        electrification=electrification), {}
