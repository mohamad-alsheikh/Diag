"""Brand data (module addresses, names, data identifiers) from JSON files.

Files live in cardiag/data/brands/<brand>.json, so they can be extended and
corrected without touching the code. Every module and every data identifier
MUST say where it comes from ("source") and whether it has been confirmed on
a real car ("verified"). Anything unverified is shown that way in the window
and in the report. load_brand() refuses a file that breaks these rules.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .services import PROTOCOLS

BRANDS_DIR = Path(__file__).resolve().parent.parent / "data" / "brands"

ROLES = ("engine", "transmission", "abs", "airbag", "body", "cluster", "other")
FORMATS = ("ascii", "hex")
# Which service reads a data identifier, and for which protocol.
ID_SERVICES = {0x22: "uds", 0x1A: "kwp", 0x21: "kwp"}


class BrandDataError(Exception):
    """A brand file is missing, unreadable or breaks the rules above."""
    key = "brand_data"


def _hex(value, what: str, path: str) -> int:
    try:
        return int(str(value), 16)
    except (TypeError, ValueError):
        raise BrandDataError(f"{path}: {what} must be a hex number, got {value!r}") from None


def _names(obj, path: str) -> dict[str, str]:
    names = obj.get("name")
    if not isinstance(names, dict) or not names.get("en") or not names.get("ar"):
        raise BrandDataError(f"{path}: 'name' needs both 'en' and 'ar'")
    return {"en": names["en"], "ar": names["ar"]}


def _provenance(obj, path: str) -> tuple[str, bool]:
    source = obj.get("source")
    if not isinstance(source, str) or not source.strip():
        raise BrandDataError(f"{path}: every entry must record its 'source'")
    verified = obj.get("verified")
    if not isinstance(verified, bool):
        raise BrandDataError(f"{path}: 'verified' must be true or false")
    return source.strip(), verified


@dataclass(frozen=True)
class ModuleDef:
    key: str
    role: str
    names: dict[str, str] = field(hash=False, compare=False)
    request_id: int
    response_id: int
    tx_ext: int | None
    rx_ext: int | None
    protocol: str            # "uds", "kwp" or "auto" (probe both)
    source: str
    verified: bool
    notes: str = ""
    # the long name with the short one in brackets, e.g. "Engine Control
    # Module (ECM)", for the Auto scan list; optional ("full" in the file)
    full_names: dict[str, str] = field(default_factory=dict, hash=False, compare=False)

    def name(self, lang: str) -> str:
        return self.names.get(lang) or self.names["en"]

    def full_name(self, lang: str) -> str:
        return self.full_names.get(lang) or self.full_names.get("en") or self.name(lang)

    @property
    def uid(self) -> int:
        """Unique number for this module (two modules can share a CAN ID
        when extended addressing is used)."""
        return (self.response_id << 8) | (self.rx_ext if self.rx_ext is not None else 0xFF)

    @property
    def address_text(self) -> str:
        # letters (not '+') keep the text in one left-to-right piece inside Arabic
        text = f"{self.request_id:X}/{self.response_id:X}"
        if self.tx_ext is not None:
            text += f" ext {self.tx_ext:02X}"
        return text


@dataclass(frozen=True)
class DataIdDef:
    key: str
    service: int             # 0x22 (UDS), 0x1A or 0x21 (KWP)
    ident: int               # the identifier (2 bytes for 0x22, 1 byte for KWP)
    names: dict[str, str] = field(hash=False, compare=False)
    fmt: str
    source: str
    verified: bool
    modules: tuple[str, ...] = ()     # empty = every module

    @property
    def protocol(self) -> str:
        return ID_SERVICES[self.service]

    def name(self, lang: str) -> str:
        return self.names.get(lang) or self.names["en"]

    def request(self) -> bytes:
        if self.service == 0x22:
            return bytes([0x22, self.ident >> 8, self.ident & 0xFF])
        return bytes([self.service, self.ident])

    def applies_to(self, module: ModuleDef) -> bool:
        return not self.modules or module.key in self.modules


@dataclass(frozen=True)
class Brand:
    key: str
    names: dict[str, str] = field(hash=False, compare=False)
    bitrate: int
    extended_ids: bool
    bus_source: str
    bus_verified: bool
    modules: tuple[ModuleDef, ...]
    data_ids: tuple[DataIdDef, ...]

    def name(self, lang: str) -> str:
        return self.names.get(lang) or self.names["en"]

    def module_by_uid(self, uid: int) -> ModuleDef | None:
        return next((m for m in self.modules if m.uid == uid), None)


def _module(obj: dict, path: str) -> ModuleDef:
    key = obj.get("key")
    if not key:
        raise BrandDataError(f"{path}: module without 'key'")
    p = f"{path}: module {key}"
    role = obj.get("role")
    if role not in ROLES:
        raise BrandDataError(f"{p}: role must be one of {ROLES}")
    protocol = obj.get("protocol", "auto")
    if protocol not in (*PROTOCOLS, "auto"):
        raise BrandDataError(f"{p}: protocol must be uds, kwp or auto")
    source, verified = _provenance(obj, p)
    tx_ext = obj.get("ext_address")
    rx_ext = obj.get("reply_ext_address", tx_ext)
    return ModuleDef(
        key=key, role=role, names=_names(obj, p),
        request_id=_hex(obj.get("request_id"), "request_id", p),
        response_id=_hex(obj.get("response_id"), "response_id", p),
        tx_ext=None if tx_ext is None else _hex(tx_ext, "ext_address", p),
        rx_ext=None if rx_ext is None else _hex(rx_ext, "reply_ext_address", p),
        protocol=protocol, source=source, verified=verified, notes=obj.get("notes", ""),
        full_names=_names({"name": obj["full"]}, p + " full") if "full" in obj else {})


def _data_id(obj: dict, path: str, module_keys: set[str]) -> DataIdDef:
    key = obj.get("key")
    if not key:
        raise BrandDataError(f"{path}: data identifier without 'key'")
    p = f"{path}: data identifier {key}"
    service = _hex(obj.get("service"), "service", p)
    if service not in ID_SERVICES:
        raise BrandDataError(f"{p}: service must be 22 (UDS), 1A or 21 (KWP)")
    ident = _hex(obj.get("id"), "id", p)
    if ident > (0xFFFF if service == 0x22 else 0xFF):
        raise BrandDataError(f"{p}: id too large for service {service:02X}")
    fmt = obj.get("format", "hex")
    if fmt not in FORMATS:
        raise BrandDataError(f"{p}: format must be one of {FORMATS}")
    modules = tuple(obj.get("modules", ()))
    unknown = set(modules) - module_keys
    if unknown:
        raise BrandDataError(f"{p}: unknown modules {sorted(unknown)}")
    source, verified = _provenance(obj, p)
    return DataIdDef(key=key, service=service, ident=ident, names=_names(obj, p), fmt=fmt,
                     source=source, verified=verified, modules=modules)


def parse_brand(data: dict, path: str = "brand") -> Brand:
    if not isinstance(data, dict) or not data.get("key"):
        raise BrandDataError(f"{path}: missing 'key'")
    bus = data.get("bus") or {}
    bus_source, bus_verified = _provenance(bus, f"{path}: bus")
    bits = bus.get("id_bits")
    if bits not in (11, 29):
        raise BrandDataError(f"{path}: bus.id_bits must be 11 or 29")
    modules = tuple(_module(m, path) for m in data.get("modules", []))
    if not modules:
        raise BrandDataError(f"{path}: no modules")
    keys = [m.key for m in modules]
    if len(set(keys)) != len(keys):
        raise BrandDataError(f"{path}: duplicate module keys")
    if len({m.uid for m in modules}) != len(modules):
        raise BrandDataError(f"{path}: two modules use the same reply address")
    data_ids = tuple(_data_id(d, path, set(keys)) for d in data.get("data_ids", []))
    return Brand(key=data["key"], names=_names(data, path), bitrate=int(bus.get("bitrate", 0)),
                 extended_ids=bits == 29, bus_source=bus_source, bus_verified=bus_verified,
                 modules=modules, data_ids=data_ids)


@lru_cache(maxsize=None)
def load_brand(key: str) -> Brand:
    path = BRANDS_DIR / f"{key}.json"
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise BrandDataError(f"{path.name}: {e}") from e
    return parse_brand(data, path.name)


def list_brands() -> list[str]:
    """Brands that have a brand file (index.json is the brand list, not a brand)."""
    return sorted(p.stem for p in BRANDS_DIR.glob("*.json") if p.stem != "index")
