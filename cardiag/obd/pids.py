"""OBD2 Mode 01 PIDs (SAE J1979) and how to turn their raw bytes into values.

Each entry: PID number -> Pid(name, number of data bytes, unit, decode function).
The decode function receives the raw data bytes (A, B, C, D ...).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Pid:
    pid: int
    name: str
    size: int
    unit: str
    decode: Callable[[bytes], object]
    live: bool = True     # sensible to show on the live dashboard

    def value(self, raw: bytes):
        return self.decode(raw[: self.size])


def _u16(d):
    return (d[0] << 8) | d[1]


def _pct(d):
    return round(d[0] * 100 / 255, 1)


def _trim(d):
    return round((d[0] - 128) * 100 / 128, 1)


def _temp(d):
    return d[0] - 40


def _o2_narrow(d):
    return round(d[0] / 200, 3)   # byte B (sensor trim) is rarely useful


def _lambda(d):
    return round(_u16(d) * 2 / 65536, 3)


@dataclass(frozen=True)
class MonitorStatus:
    """PID 01, byte A: warning light (MIL) on/off and number of confirmed codes."""
    mil_on: bool
    dtc_count: int

    def __str__(self):
        return f"MIL {'ON' if self.mil_on else 'OFF'}, {self.dtc_count} DTC(s)"


def _monitor_status(d):
    return MonitorStatus(bool(d[0] & 0x80), d[0] & 0x7F)


_FUEL_SYS = {0: "-", 1: "Open loop (cold)", 2: "Closed loop", 4: "Open loop (load/decel)",
             8: "Open loop (fault)", 16: "Closed loop (fault)"}

_FUEL_TYPE = {1: "Gasoline", 2: "Methanol", 3: "Ethanol", 4: "Diesel", 5: "LPG",
              6: "CNG", 7: "Propane", 8: "Electric", 9: "Bifuel gasoline",
              17: "Hybrid gasoline", 18: "Hybrid ethanol", 19: "Hybrid diesel",
              20: "Hybrid electric"}


def _signed16(d):
    v = _u16(d)
    return v - 0x10000 if v & 0x8000 else v


PID_LIST = [
    Pid(0x01, "Monitor status / MIL", 4, "", _monitor_status, live=False),
    Pid(0x03, "Fuel system status", 2, "", lambda d: _FUEL_SYS.get(d[0], hex(d[0]))),
    Pid(0x04, "Calculated engine load", 1, "%", _pct),
    Pid(0x05, "Coolant temperature", 1, "°C", _temp),
    Pid(0x06, "Short term fuel trim B1", 1, "%", _trim),
    Pid(0x07, "Long term fuel trim B1", 1, "%", _trim),
    Pid(0x08, "Short term fuel trim B2", 1, "%", _trim),
    Pid(0x09, "Long term fuel trim B2", 1, "%", _trim),
    Pid(0x0A, "Fuel pressure", 1, "kPa", lambda d: d[0] * 3),
    Pid(0x0B, "Intake manifold pressure", 1, "kPa", lambda d: d[0]),
    Pid(0x0C, "Engine RPM", 2, "rpm", lambda d: round(_u16(d) / 4)),
    Pid(0x0D, "Vehicle speed", 1, "km/h", lambda d: d[0]),
    Pid(0x0E, "Timing advance", 1, "°", lambda d: d[0] / 2 - 64),
    Pid(0x0F, "Intake air temperature", 1, "°C", _temp),
    Pid(0x10, "MAF air flow", 2, "g/s", lambda d: round(_u16(d) / 100, 2)),
    Pid(0x11, "Throttle position", 1, "%", _pct),
    Pid(0x13, "O2 sensors present", 1, "", lambda d: f"0b{d[0]:08b}", live=False),
    *[Pid(0x14 + i, f"O2 sensor {i + 1} voltage", 2, "V", _o2_narrow) for i in range(8)],
    Pid(0x1C, "OBD standard", 1, "", lambda d: d[0], live=False),
    Pid(0x1F, "Run time since start", 2, "s", _u16),
    Pid(0x21, "Distance with MIL on", 2, "km", _u16),
    Pid(0x22, "Fuel rail pressure (rel.)", 2, "kPa", lambda d: round(_u16(d) * 0.079, 1)),
    Pid(0x23, "Fuel rail pressure (gauge)", 2, "kPa", lambda d: _u16(d) * 10),
    *[Pid(0x24 + i, f"O2 sensor {i + 1} lambda", 4, "λ", _lambda) for i in range(8)],
    Pid(0x2C, "Commanded EGR", 1, "%", _pct),
    Pid(0x2D, "EGR error", 1, "%", _trim),
    Pid(0x2E, "Commanded evap purge", 1, "%", _pct),
    Pid(0x2F, "Fuel tank level", 1, "%", _pct),
    Pid(0x30, "Warm-ups since codes cleared", 1, "", lambda d: d[0]),
    Pid(0x31, "Distance since codes cleared", 2, "km", _u16),
    Pid(0x32, "Evap system vapour pressure", 2, "Pa", lambda d: _signed16(d) / 4),
    Pid(0x33, "Barometric pressure", 1, "kPa", lambda d: d[0]),
    *[Pid(0x34 + i, f"O2 sensor {i + 1} lambda (current)", 4, "λ", _lambda) for i in range(8)],
    Pid(0x3C, "Catalyst temp B1S1", 2, "°C", lambda d: round(_u16(d) / 10 - 40, 1)),
    Pid(0x3D, "Catalyst temp B2S1", 2, "°C", lambda d: round(_u16(d) / 10 - 40, 1)),
    Pid(0x3E, "Catalyst temp B1S2", 2, "°C", lambda d: round(_u16(d) / 10 - 40, 1)),
    Pid(0x3F, "Catalyst temp B2S2", 2, "°C", lambda d: round(_u16(d) / 10 - 40, 1)),
    Pid(0x41, "Monitor status this cycle", 4, "", lambda d: d.hex(" "), live=False),
    Pid(0x42, "Control module voltage", 2, "V", lambda d: round(_u16(d) / 1000, 2)),
    Pid(0x43, "Absolute load", 2, "%", lambda d: round(_u16(d) * 100 / 255, 1)),
    Pid(0x44, "Commanded lambda", 2, "λ", _lambda),
    Pid(0x45, "Relative throttle position", 1, "%", _pct),
    Pid(0x46, "Ambient air temperature", 1, "°C", _temp),
    Pid(0x47, "Absolute throttle position B", 1, "%", _pct),
    Pid(0x48, "Absolute throttle position C", 1, "%", _pct),
    Pid(0x49, "Accelerator pedal position D", 1, "%", _pct),
    Pid(0x4A, "Accelerator pedal position E", 1, "%", _pct),
    Pid(0x4B, "Accelerator pedal position F", 1, "%", _pct),
    Pid(0x4C, "Commanded throttle actuator", 1, "%", _pct),
    Pid(0x4D, "Time run with MIL on", 2, "min", _u16),
    Pid(0x4E, "Time since codes cleared", 2, "min", _u16),
    Pid(0x51, "Fuel type", 1, "", lambda d: _FUEL_TYPE.get(d[0], d[0]), live=False),
    Pid(0x52, "Ethanol fuel", 1, "%", _pct),
    Pid(0x59, "Fuel rail absolute pressure", 2, "kPa", lambda d: _u16(d) * 10),
    Pid(0x5A, "Relative accelerator pedal", 1, "%", _pct),
    Pid(0x5B, "Hybrid battery remaining", 1, "%", _pct),
    Pid(0x5C, "Engine oil temperature", 1, "°C", _temp),
    Pid(0x5D, "Fuel injection timing", 2, "°", lambda d: round(_u16(d) / 128 - 210, 2)),
    Pid(0x5E, "Engine fuel rate", 2, "L/h", lambda d: round(_u16(d) / 20, 2)),
    Pid(0x61, "Driver demand torque", 1, "%", lambda d: d[0] - 125),
    Pid(0x62, "Actual engine torque", 1, "%", lambda d: d[0] - 125),
    Pid(0x63, "Reference engine torque", 2, "Nm", _u16),
    Pid(0xA6, "Odometer", 4, "km", lambda d: int.from_bytes(d[:4], "big") / 10),
]

PIDS: dict[int, Pid] = {p.pid: p for p in PID_LIST}

# PIDs that report which other PIDs are supported (bitmaps)
SUPPORT_PIDS = (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0, 0xE0)


def parse_support_bitmap(base: int, data: bytes) -> set[int]:
    """4 bytes -> set of supported PIDs base+1 .. base+32."""
    bits = int.from_bytes(data[:4], "big")
    return {base + i + 1 for i in range(32) if bits & (1 << (31 - i))}
