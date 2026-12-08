"""Talk to ONE module over ISO-TP, with UDS or KWP-on-CAN services.

Read-only: every request passes services.check() first (see services.py).

Fault code formats
  UDS 0x19 0x02 reply : 59 02 <mask> then 4 bytes per code: 3-byte DTC + status
                        (status bits: 0x08 confirmed, 0x04 pending, others = history)
  KWP 0x18 reply      : 58 <count> then 3 bytes per code: 2-byte DTC + status
                        (status bits 6-5: 11 present, 10 maturing, 01 stored/not present)
The 2 code bytes use the usual SAE letter/digit layout (P/C/B/U). The 3rd UDS
byte is the "failure type"; it is shown after a dash (C1241-1F) when not 00.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ..obd.dtc import Dtc, decode_dtc
from ..transport import CanBus, IsoTp, IsoTpError, physical
from . import services
from .brands import DataIdDef, ModuleDef
from .services import KWP, UDS

log = logging.getLogger("cardiag.diag")

# Fault code types shown for modules ("Permanent" is an OBD2 emissions idea).
MODULE_KINDS = ("Stored", "Pending", "History")


class DiagError(Exception):
    """A module problem. 'key' names a translated message (errors.<key>)."""

    def __init__(self, message: str = "", key: str = "module_error"):
        super().__init__(message)
        self.key = key


def uds_kind(status: int) -> str | None:
    if status & 0x08:
        return "Stored"
    if status & 0x04:
        return "Pending"
    return "History" if status else None


def kwp_kind(status: int) -> str:
    state = (status >> 5) & 0x03
    return {0b11: "Stored", 0b10: "Pending"}.get(state, "History")


def uds_code(b1: int, b2: int, b3: int) -> str:
    code = decode_dtc(b1, b2)
    return f"{code}-{b3:02X}" if b3 else code


def parse_uds_dtcs(data: bytes) -> list[tuple[str, str]]:
    """59 02 mask [dtc(3) status]* -> [(code, kind)]."""
    return [(code, kind) for code, kind, _ in parse_uds_dtc_status(data)]


def parse_uds_dtc_status(data: bytes) -> list[tuple[str, str, bool]]:
    """59 02 mask [dtc(3) status]* -> [(code, kind, active)]. 'active' is the
    testFailed bit (0x01): the fault is present at the time of the request."""
    if len(data) < 3 or data[0] != 0x59 or data[1] != 0x02:
        raise DiagError(f"Unexpected DTC reply {data.hex(' ')}", key="module_bad_reply")
    out = []
    body = data[3:]
    for i in range(0, len(body) - 3, 4):
        b1, b2, b3, status = body[i:i + 4]
        if not (b1 or b2 or b3):
            continue
        kind = uds_kind(status)
        if kind:
            out.append((uds_code(b1, b2, b3), kind, bool(status & 0x01)))
    return out


def parse_kwp_dtcs(data: bytes) -> list[tuple[str, str]]:
    """58 count [dtc(2) status]* -> [(code, kind)]."""
    if len(data) < 2 or data[0] != 0x58:
        raise DiagError(f"Unexpected DTC reply {data.hex(' ')}", key="module_bad_reply")
    out = []
    body = data[2:]
    for i in range(0, len(body) - 2, 3):
        b1, b2, status = body[i:i + 3]
        if b1 or b2:
            out.append((decode_dtc(b1, b2), kwp_kind(status)))
    return out


def decode_value(raw: bytes, fmt: str) -> str:
    if fmt == "ascii":
        text = "".join(chr(b) for b in raw if 0x20 <= b < 0x7F).strip()
        if text:
            return text
    return raw.hex(" ").upper()


@dataclass
class Reply:
    data: bytes

    @property
    def negative(self) -> bool:
        return len(self.data) >= 3 and self.data[0] == 0x7F

    @property
    def nrc(self) -> int | None:
        return self.data[2] if self.negative else None


class DiagClient:
    def __init__(self, bus: CanBus, module: ModuleDef, timeout: float = 0.5):
        self.module = module
        self.iso = IsoTp(bus, physical(module.request_id, module.response_id, bus.extended,
                                       module.tx_ext, module.rx_ext))
        self.protocol: str | None = module.protocol if module.protocol in (UDS, KWP) else None
        self.timeout = timeout

    # ------------------------------------------------------------------ plumbing
    def _request(self, payload: bytes, protocol: str | None = None,
                 allow_clear: bool = False, timeout: float | None = None) -> Reply | None:
        protocol = protocol or self.protocol
        if protocol is None:
            raise DiagError("Protocol not known yet", key="module_error")
        services.check(protocol, payload, allow_clear)     # read-only guard
        replies = self.iso.request(payload, ecu_id=self.module.response_id,
                                   timeout=timeout or self.timeout)
        return Reply(replies[0].data) if replies else None

    # ------------------------------------------------------------------ detect
    def detect(self) -> str | None:
        """Find out whether the module speaks UDS or KWP-on-CAN.

        Asks for the DEFAULT session (the session a module is already in, so
        nothing changes in the car). UDS answers 50 01, KWP answers 50 81.
        Returns "uds", "kwp", or None when the module does not answer at all.
        Raises DiagError when it answers but accepts neither.
        """
        order = [self.module.protocol] if self.module.protocol in (UDS, KWP) else []
        order += [p for p in (UDS, KWP) if p not in order]
        answered = False
        for protocol in order:
            sub = 0x01 if protocol == UDS else 0x81
            reply = self._request(bytes([0x10, sub]), protocol)
            if reply is None:
                continue
            answered = True
            if reply.data[:2] == bytes([0x50, sub]):
                self.protocol = protocol
                return protocol
            log.info("Module %s: %s session request answered %s", self.module.key,
                     protocol.upper(), reply.data.hex(" ").upper())
        if answered:
            raise DiagError(f"Module {self.module.key} answered but accepted neither UDS nor KWP",
                            key="module_unknown_protocol")
        return None

    # ------------------------------------------------------------------ codes
    def read_dtcs(self) -> list[Dtc]:
        if self.protocol == UDS:
            reply = self._request(b"\x19\x02\xFF", timeout=1.5)
            if reply is not None and reply.negative and reply.nrc in (0x12, 0x31):
                reply = self._request(b"\x19\x02\x0D", timeout=1.5)   # narrower mask
            parse = parse_uds_dtc_status
        else:
            # status FF = all codes, group FF00 = all groups
            reply = self._request(b"\x18\x02\xFF\x00", timeout=1.5)
            # KWP2000 on CAN: no "failing now" bit is used (not marked active)
            def parse(data):
                return [(code, kind, False) for code, kind in parse_kwp_dtcs(data)]
        if reply is None:
            raise DiagError(f"Module {self.module.key} did not answer the code request",
                            key="module_no_codes_reply")
        if reply.negative:
            raise DiagError(f"Module {self.module.key} refused the code request "
                            f"(NRC {reply.nrc:02X})", key="module_codes_refused")
        return [Dtc(code, kind, self.module.uid, self.module.key, active)
                for code, kind, active in parse(reply.data)]

    def clear_dtcs(self, confirmed: bool) -> str:
        """Clear this module's codes. 'confirmed' must come from the user's
        explicit OK after the battery check. Returns 'OK', 'NRC:XX' or 'NO_ANSWER'."""
        if not confirmed:
            raise services.BlockedServiceError("Clearing codes needs the user's confirmation")
        payload = b"\x14\xFF\xFF\xFF" if self.protocol == UDS else b"\x14\xFF\x00"
        reply = self._request(payload, allow_clear=True, timeout=3.0)
        if reply is None:
            return "NO_ANSWER"
        if reply.data[:1] == b"\x54":
            return "OK"
        if reply.negative:
            return f"NRC:{reply.nrc:02X}"
        return "NO_ANSWER"

    def tester_present(self) -> bool:
        sub = 0x00 if self.protocol == UDS else 0x01
        reply = self._request(bytes([0x3E, sub]))
        return reply is not None and reply.data[:1] == b"\x7E"

    # ------------------------------------------------------------------ identification
    def read_identification(self, data_ids: list[DataIdDef]) -> list[tuple[DataIdDef, str]]:
        out = []
        for d in data_ids:
            if d.protocol != self.protocol or not d.applies_to(self.module):
                continue
            req = d.request()
            try:
                reply = self._request(req)
            except IsoTpError as e:
                log.info("Module %s: %s failed: %s", self.module.key, d.key, e)
                continue
            if reply is None or reply.negative:
                continue
            echo = len(req)                      # positive reply repeats the request
            if reply.data[0] == req[0] + 0x40 and reply.data[1:echo] == req[1:]:
                out.append((d, decode_value(reply.data[echo:], d.fmt)))
        return out
