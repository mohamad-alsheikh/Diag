"""Diagnostic Trouble Codes: decoding the 2 raw bytes and looking up a description.

Raw format (SAE J2012): first byte bits 7-6 pick the letter
    00=P (powertrain) 01=C (chassis) 10=B (body) 11=U (network)
bits 5-4 are the first digit (0-3), then three hex digits follow.
Example: 0x03 0x01 -> P0301.

Descriptions come from data files in cardiag/data/dtc/*.json so they can be
extended (and translated to Arabic later) without changing the code.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "dtc"

_LETTERS = "PCBU"


def decode_dtc(b1: int, b2: int) -> str:
    return f"{_LETTERS[b1 >> 6]}{(b1 >> 4) & 0x3}{b1 & 0xF:X}{b2 >> 4:X}{b2 & 0xF:X}"


def encode_dtc(code: str) -> bytes:
    """'P0301' -> b'\\x03\\x01' (used by the simulator and tests)."""
    letter = _LETTERS.index(code[0].upper())
    digit = int(code[1])
    rest = int(code[2:5], 16)
    return bytes([(letter << 6) | (digit << 4) | (rest >> 8), rest & 0xFF])


@lru_cache(maxsize=1)
def _descriptions() -> dict[str, str]:
    table: dict[str, str] = {}
    if DATA_DIR.is_dir():
        for f in sorted(DATA_DIR.glob("*.json")):
            with open(f, encoding="utf-8") as fh:
                table.update({k.upper(): v for k, v in json.load(fh).items()
                              if not k.startswith("_")})
    return table


def is_manufacturer_specific(code: str) -> bool:
    """P1xxx, P30xx-P33xx, B1/B2, C1/C2, U1/U2 are defined by each car maker."""
    letter, d = code[0].upper(), code[1]
    if letter == "P":
        return d == "1" or (d == "3" and code[2] in "0123")
    return d in "12"


def describe(code: str) -> str:
    desc = _descriptions().get(code.upper())
    if desc:
        return desc
    if is_manufacturer_specific(code):
        return "Manufacturer-specific code (needs brand data)"
    return "Generic code - description not in database yet"


@dataclass
class Dtc:
    code: str
    kind: str          # "Stored", "Pending" or "Permanent"
    ecu_id: int
    ecu_name: str = ""

    @property
    def description(self) -> str:
        return describe(self.code)


def parse_dtc_response(data: bytes) -> list[str]:
    """Parse a 0x43 / 0x47 / 0x4A reply on CAN.

    On CAN the reply is: [0x4x, count, b1, b2, b1, b2 ...].
    Some ECUs omit the count byte, so we detect that by the length.
    """
    body = data[1:]
    if len(body) % 2 == 1:          # odd -> first byte is the count
        body = body[1:]
    codes = []
    for i in range(0, len(body) - 1, 2):
        b1, b2 = body[i], body[i + 1]
        if b1 == 0 and b2 == 0:
            continue
        codes.append(decode_dtc(b1, b2))
    return codes
