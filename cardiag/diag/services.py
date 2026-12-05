"""Which diagnostic services this program may send to a module.

This is a READ-ONLY tool. Every request to a module goes through check(),
which only lets through the services listed in ALLOWED. Anything that writes,
programs, resets, unlocks or controls the car is refused before a single byte
is sent, whatever the caller asks for.

Two protocol families are supported on CAN:
  UDS  (ISO 14229)          - most newer modules
  KWP  (KWP2000 services, ISO 14230-3, carried over CAN/ISO-TP)
                            - many 2010-2018 Toyota modules ("KWP on CAN")
"""

from __future__ import annotations

UDS = "uds"
KWP = "kwp"
PROTOCOLS = (UDS, KWP)

CLEAR_DTC = 0x14     # same service number in UDS and KWP

# service -> allowed first parameter byte (sub-function), or None = any
# parameter (pure read services such as "read data by identifier").
ALLOWED: dict[str, dict[int, frozenset[int] | None]] = {
    UDS: {
        0x10: frozenset({0x01, 0x03}),        # session: default, extended (NOT programming 0x02)
        0x3E: frozenset({0x00, 0x80}),        # tester present
        0x19: frozenset({0x01, 0x02, 0x0A}),  # read DTC info: count / by status / supported
        0x22: None,                           # read data by identifier
        CLEAR_DTC: None,                      # clear DTCs (only with allow_clear=True)
    },
    KWP: {
        0x10: frozenset({0x81}),              # session: default only
        0x3E: frozenset({0x01, 0x02}),        # tester present
        0x18: None,                           # read DTCs by status
        0x1A: None,                           # read ECU identification
        0x21: None,                           # read data by local identifier
        CLEAR_DTC: None,                      # clear diagnostic information (allow_clear=True)
    },
}

# Never sent, listed so tests and readers can see the intent explicitly.
# (Anything not in ALLOWED is refused anyway.)
BLOCKED = {
    0x11: "ECU reset",
    0x23: "read memory by address",
    0x27: "security access (unlock)",
    0x28: "communication control",
    0x2E: "write data by identifier",
    0x2F: "input/output control",
    0x30: "input/output control (KWP)",
    0x31: "routine control",
    0x34: "request download (programming)",
    0x35: "request upload",
    0x36: "transfer data (programming)",
    0x37: "request transfer exit",
    0x3B: "write data by local identifier (KWP)",
    0x3D: "write memory by address",
    0x85: "control DTC setting",
}


class BlockedServiceError(Exception):
    """A request that this read-only tool refuses to send."""
    key = "service_blocked"


def check(protocol: str, payload: bytes, allow_clear: bool = False) -> None:
    """Raise BlockedServiceError unless 'payload' is an allowed request."""
    if protocol not in ALLOWED:
        raise BlockedServiceError(f"Unknown protocol {protocol!r}")
    if not payload:
        raise BlockedServiceError("Empty request")
    sid = payload[0]
    table = ALLOWED[protocol]
    if sid not in table:
        what = BLOCKED.get(sid, "not on the read-only list")
        raise BlockedServiceError(f"Service 0x{sid:02X} ({what}) is blocked")
    if sid == CLEAR_DTC and not allow_clear:
        raise BlockedServiceError("Clearing codes needs the user's confirmation first")
    subs = table[sid]
    if subs is not None:
        if len(payload) < 2 or payload[1] not in subs:
            sub = f"0x{payload[1]:02X}" if len(payload) > 1 else "none"
            raise BlockedServiceError(f"Service 0x{sid:02X} with parameter {sub} is blocked")
