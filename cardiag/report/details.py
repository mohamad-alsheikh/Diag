"""Facts the technician adds before saving a report: odometer (only when the
car does not report it), license plate, customer, technician, repair order
number and notes. All optional, never guessed. Kept for the session.

No window code here, so it can be tested.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ODO_VEHICLE = "vehicle"          # read from the car (OBD2 Mode 01 PID A6): locked
ODO_TECHNICIAN = "technician"    # typed by the technician
MAX_ODOMETER_KM = 2_000_000

TEXT_LIMITS = {"plate": 20, "customer_name": 60, "customer_phone": 25, "technician": 60,
               "repair_order": 30, "notes": 1500}
_PHONE = re.compile(r"^\+?[0-9][0-9 \-]*$")


@dataclass(frozen=True)
class ReportDetails:
    odometer_typed: float | None = None    # only used when the car gives none
    plate: str = ""
    customer_name: str = ""
    customer_phone: str = ""
    technician: str = ""
    repair_order: str = ""
    notes: str = ""


def clean(text: str | None, field: str) -> str:
    """Trim spaces (and line breaks, except in notes) and cut to the length limit."""
    text = (text or "").strip()
    if field != "notes":
        text = " ".join(text.split())
    return text[:TEXT_LIMITS[field]]


def parse_odometer(text: str | None) -> tuple[float | None, str | None]:
    """Typed odometer in km -> (value, None), or (None, error key). Empty is
    allowed (no value). Spaces and thousands separators are ignored."""
    t = (text or "").strip().replace(",", "").replace(" ", "").replace("٬", "")
    t = t.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    if t.lower().endswith("km"):
        t = t[:-2]
    if not t:
        return None, None
    try:
        value = float(t)
    except ValueError:
        return None, "report.err_odometer_number"
    if not (0 <= value <= MAX_ODOMETER_KM):
        return None, "report.err_odometer_range"
    return round(value, 1), None


def phone_error(text: str | None) -> str | None:
    t = clean(text, "customer_phone")
    if t and not _PHONE.match(t):
        return "report.err_phone"
    return None


def validate(form: dict[str, str], car_odometer: float | None
             ) -> tuple[ReportDetails | None, dict[str, str]]:
    """Form texts -> (details, {}) or (None, {field: error key}). When the car
    gave its odometer, the typed field is ignored: it is locked in the form."""
    errors: dict[str, str] = {}
    odo = None
    if car_odometer is None:
        odo, err = parse_odometer(form.get("odometer"))
        if err:
            errors["odometer"] = err
    err = phone_error(form.get("customer_phone"))
    if err:
        errors["customer_phone"] = err
    if errors:
        return None, errors
    return ReportDetails(odometer_typed=odo,
                         **{f: clean(form.get(f), f) for f in TEXT_LIMITS}), {}


def odometer_for_report(car_odometer: float | None, details: ReportDetails
                        ) -> tuple[float | None, str | None]:
    """(km, source). The car's value always wins and cannot be changed."""
    if car_odometer is not None:
        return car_odometer, ODO_VEHICLE
    if details.odometer_typed is not None:
        return details.odometer_typed, ODO_TECHNICIAN
    return None, None


def form_values(details: ReportDetails, car_odometer: float | None) -> dict[str, str]:
    """What the form shows when it opens."""
    odo = car_odometer if car_odometer is not None else details.odometer_typed
    values = {f: getattr(details, f) for f in TEXT_LIMITS}
    values["odometer"] = format_km(odo) if odo is not None else ""
    return values


def format_km(value: float) -> str:
    """123456.7 -> '123,457' (whole km, thousands separated)."""
    return f"{round(value):,}"
