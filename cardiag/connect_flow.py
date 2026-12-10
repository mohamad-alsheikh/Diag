"""Step 2 of the app, "Connect and identify": what the page shows and whether
the user may go on to step 3. No window code here, so it can be tested.

The steps are: 1 Brand, 2 Connect, 3 Diagnose. Step 3 opens only when a cable
is connected and the car is identified: a VIN that matches the chosen brand,
or whose make we do not know. A VIN of another brand family blocks step 3.
Without a VIN the user may still go on after a warning ("Continue without
VIN"). A VIN read from the car always wins over a typed one.
"""

from __future__ import annotations

from dataclasses import dataclass

from .vin import MATCH, MISMATCH, NO_BRAND, UNKNOWN, brand_check, make_for_vin, year_from_vin

STEPS = ("connect.step_brand", "connect.step_connect", "connect.step_diagnose")

# message levels, for the colour of the note
OK, INFO, WARN, ERROR = "ok", "info", "warn", "error"


@dataclass(frozen=True)
class StepView:
    vin: str | None             # the VIN in use
    source: str | None          # "car", "manual" or None
    check: str | None           # vin.MATCH / MISMATCH / UNKNOWN / NO_BRAND, or None
    make: str | None            # make name from the VIN (English and Arabic in names)
    make_names: dict | None
    year: int | None
    message_key: str | None
    level: str
    can_continue: bool
    manual_allowed: bool        # the car did not give a VIN, so one may be typed


def step_view(connected: bool, car_vin: str | None, manual_vin: str | None, choice,
              vin_read: bool = True, makes=None, vin_tried: bool = True,
              auto: bool = False, looking: bool = False) -> StepView:
    """car_vin: the VIN read from the car (only while connected); vin_read:
    no read is running now; vin_tried: "Read VIN from car" was clicked on
    this connection (Connect itself does not read the VIN); choice: the
    brand entry from the first screen, or None for Generic OBD2.
    auto: Auto Detect was picked, so choice is the brand found from the VIN
    (None: not found); looking: the NHTSA lookup, which may still find it, is
    running."""
    car_vin = car_vin if connected else None
    vin = car_vin or manual_vin
    source = "car" if car_vin else ("manual" if manual_vin else None)
    check = brand_check(vin, choice, makes) if vin else None
    make = make_for_vin(vin, makes) if vin else None
    common = dict(vin=vin, source=source, check=check,
                  make=make.name("en") if make else None,
                  make_names=dict(make.names) if make else None,
                  year=year_from_vin(vin), manual_allowed=car_vin is None)

    if check == MISMATCH:
        return StepView(**common, message_key="connect.wrong_brand", level=ERROR,
                        can_continue=False)
    if not connected:
        return StepView(**common, message_key="connect.need_connection", level=INFO,
                        can_continue=False)
    if vin is None:
        if not vin_read:
            return StepView(**common, message_key="connect.reading_vin", level=INFO,
                            can_continue=False)
        if not vin_tried:
            return StepView(**common, message_key="connect.read_vin_next", level=INFO,
                            can_continue=False)
        return StepView(**common, message_key="connect.no_vin", level=WARN,
                        can_continue=False)
    if auto:
        if choice is not None:
            return StepView(**common, message_key="connect.auto_found", level=OK,
                            can_continue=True)
        if looking:
            return StepView(**common, message_key="connect.auto_looking", level=INFO,
                            can_continue=False)
        return StepView(**common, message_key="connect.auto_unknown", level=WARN,
                        can_continue=True)
    key, level = {
        MATCH: ("connect.brand_ok", OK),
        UNKNOWN: ("connect.brand_unknown", WARN),
        NO_BRAND: ("connect.generic_ok", OK),
    }[check]
    return StepView(**common, message_key=key, level=level, can_continue=True)

