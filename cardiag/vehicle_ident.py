"""What the VIN tells us about the car beyond make and year: model, engine,
body and so on, and where that came from.

Today there is one source: NHTSA's vPIC database on this computer (see
cardiag/vpic). The VIN does not leave the computer. Later sources (NHTSA on
the internet, our own estimate from the car's data) will give the same
VehicleIdent with another `source`. No window code here, so it can be tested.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

from .vpic.decoder import VpicDecoder, VpicResult, VpicUnavailable

log = logging.getLogger("cardiag.vehicle_ident")

# where the information came from
SRC_LOCAL = "local"          # NHTSA vPIC database on this computer

# state of the lookup, for step 2
PENDING = "pending"          # running
FOUND = "found"              # NHTSA knows the car
NOT_FOUND = "not_found"      # the VIN is not in the database
NO_DATABASE = "no_database"  # the vPIC file is not installed (or is broken)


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
    """The fields we use, or None when NHTSA does not know the car."""
    if not result.decoded:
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
