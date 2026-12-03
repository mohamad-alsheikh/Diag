"""OBD2 (SAE J1979) client over CAN (ISO 15765-4).

Services used:
  01  current data (live PIDs)         03  stored fault codes
  04  clear fault codes                07  pending fault codes
  09  vehicle info (VIN, ECU name)     0A  permanent fault codes
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ..transport import OBD_11BIT, OBD_29BIT, Addressing, CanBus, EcuResponse, IsoTp
from .dtc import Dtc, parse_dtc_response
from .pids import PIDS, SUPPORT_PIDS, parse_support_bitmap

log = logging.getLogger("cardiag.obd")


class ObdError(Exception):
    pass


@dataclass(frozen=True)
class ProtocolOption:
    label: str
    bitrate: int
    addressing: Addressing


PROTOCOLS = [
    ProtocolOption("CAN 11-bit 500 kbit/s", 500_000, OBD_11BIT),
    ProtocolOption("CAN 29-bit 500 kbit/s", 500_000, OBD_29BIT),
    ProtocolOption("CAN 11-bit 250 kbit/s", 250_000, OBD_11BIT),
    ProtocolOption("CAN 29-bit 250 kbit/s", 250_000, OBD_29BIT),
]

NRC_TEXT = {
    0x10: "general reject", 0x11: "service not supported", 0x12: "sub-function not supported",
    0x13: "incorrect message length", 0x21: "busy - repeat request",
    0x22: "conditions not correct (e.g. engine running?)", 0x31: "request out of range",
    0x33: "security access denied", 0x78: "response pending",
}

_DEFAULT_NAMES_11 = {0x7E8: "Engine (ECM)", 0x7E9: "Transmission (TCM)", 0x7EA: "Hybrid / other"}
_DEFAULT_NAMES_29 = {0x10: "Engine (ECM)", 0x18: "Transmission (TCM)"}


class ObdClient:
    def __init__(self, bus: CanBus):
        self.bus = bus
        self.protocol: ProtocolOption | None = None
        self.isotp: IsoTp | None = None
        self.ecus: list[int] = []
        self.ecu_names: dict[int, str] = {}
        self.supported: dict[int, set[int]] = {}
        self.multi_pid = True

    # ------------------------------------------------------------------ connect
    @property
    def connected(self) -> bool:
        return self.isotp is not None

    def connect(self, option: ProtocolOption | None = None) -> ProtocolOption:
        """Open the bus. option=None tries every CAN setting until the car answers."""
        self.disconnect()
        candidates = [option] if option else PROTOCOLS
        for opt in candidates:
            log.info("Trying %s", opt.label)
            self.bus.open(opt.bitrate, opt.addressing.extended, list(opt.addressing.rx_filters))
            iso = IsoTp(self.bus, opt.addressing)
            try:
                replies = [r for r in iso.request(b"\x01\x00", timeout=0.4)
                           if r.data[:2] == b"\x41\x00"]
            except Exception as e:
                log.warning("%s: %s", opt.label, e)
                replies = []
            if replies:
                self.protocol, self.isotp = opt, iso
                self.ecus = sorted({r.ecu_id for r in replies})
                for r in replies:
                    self.supported[r.ecu_id] = parse_support_bitmap(0, r.data[2:6])
                log.info("Connected with %s, ECUs: %s", opt.label,
                         ", ".join(f"{e:X}" for e in self.ecus))
                return opt
            self.bus.close()
        raise ObdError(
            "No answer from the car. Check: ignition ON, cable firmly in the OBD port, "
            "and that the car uses CAN (most cars from 2008 onward do).")

    def disconnect(self):
        self.isotp = None
        self.protocol = None
        self.ecus = []
        self.ecu_names = {}
        self.supported = {}
        self.multi_pid = True
        self.bus.close()

    def _require(self) -> IsoTp:
        if not self.isotp:
            raise ObdError("Not connected")
        return self.isotp

    # ------------------------------------------------------------------ helpers
    def ecu_label(self, ecu_id: int) -> str:
        name = self.ecu_names.get(ecu_id)
        if not name:
            if self.protocol and self.protocol.addressing.extended:
                name = _DEFAULT_NAMES_29.get(ecu_id & 0xFF, "ECU")
            else:
                name = _DEFAULT_NAMES_11.get(ecu_id, "ECU")
        return f"{name} [{ecu_id:X}]"

    @property
    def engine_ecu(self) -> int | None:
        if not self.ecus:
            return None
        preferred = 0x18DAF110 if self.protocol.addressing.extended else 0x7E8
        return preferred if preferred in self.ecus else self.ecus[0]

    @staticmethod
    def _positive(replies: list[EcuResponse], sid: int) -> list[EcuResponse]:
        out = []
        for r in replies:
            if r.data and r.data[0] == sid + 0x40:
                out.append(r)
            elif r.is_negative:
                log.info("ECU %X rejected 0x%02X: %s", r.ecu_id, sid,
                         NRC_TEXT.get(r.nrc, f"NRC 0x{r.nrc:02X}"))
        return out

    # ------------------------------------------------------------------ info
    def read_supported_pids(self) -> dict[int, set[int]]:
        iso = self._require()
        result: dict[int, set[int]] = {}
        for base in SUPPORT_PIDS:
            if base and not any(base in s for s in result.values()):
                break
            for r in self._positive(iso.request(bytes([0x01, base])), 0x01):
                if len(r.data) >= 6 and r.data[1] == base:
                    result.setdefault(r.ecu_id, set()).update(
                        parse_support_bitmap(base, r.data[2:6]))
        self.supported = result
        return result

    def read_vin(self) -> str | None:
        iso = self._require()
        for r in self._positive(iso.request(b"\x09\x02", timeout=1.5), 0x09):
            if len(r.data) < 3 or r.data[1] != 0x02:
                continue
            text = "".join(chr(b) for b in r.data[2:]
                           if 0x30 <= b <= 0x39 or 0x41 <= b <= 0x5A)
            if len(text) >= 17:
                return text[-17:]
        return None

    def read_ecu_names(self) -> dict[int, str]:
        iso = self._require()
        for r in self._positive(iso.request(b"\x09\x0A", timeout=1.0), 0x09):
            if len(r.data) > 3 and r.data[1] == 0x0A:
                raw = r.data[3:] if r.data[2] == 0x01 else r.data[2:]
                name = raw.split(b"\x00")[0].decode("ascii", "replace").strip()
                if name:
                    self.ecu_names[r.ecu_id] = name.replace("-", " ").strip()
        return self.ecu_names

    def battery_voltage(self) -> float | None:
        return self.bus.battery_voltage()

    # ------------------------------------------------------------------ DTCs
    def read_dtcs(self) -> list[Dtc]:
        iso = self._require()
        out: list[Dtc] = []
        for mode, kind in ((0x03, "Stored"), (0x07, "Pending"), (0x0A, "Permanent")):
            for r in self._positive(iso.request(bytes([mode]), timeout=1.0), mode):
                for code in parse_dtc_response(r.data):
                    out.append(Dtc(code, kind, r.ecu_id, self.ecu_label(r.ecu_id)))
        return out

    def clear_dtcs(self) -> dict[int, str]:
        """Mode 04. Returns {ecu: 'OK' or reason}. Ignition ON, engine OFF."""
        iso = self._require()
        result = {}
        for r in iso.request(b"\x04", timeout=2.0, settle=0.3):
            if r.data[:1] == b"\x44":
                result[r.ecu_id] = "OK"
            elif r.is_negative:
                result[r.ecu_id] = NRC_TEXT.get(r.nrc, f"NRC 0x{r.nrc:02X}")
        return result

    # ------------------------------------------------------------------ live data
    def _parse_mode01(self, data: bytes) -> dict[int, bytes]:
        out = {}
        i = 1
        while i < len(data):
            p = PIDS.get(data[i])
            if p is None or i + 1 + p.size > len(data):
                break
            out[data[i]] = data[i + 1:i + 1 + p.size]
            i += 1 + p.size
        return out

    def _query(self, ecu: int, pids: list[int]) -> dict[int, bytes]:
        iso = self._require()
        replies = self._positive(
            iso.request(bytes([0x01, *pids]), ecu_id=ecu, timeout=0.5), 0x01)
        return self._parse_mode01(replies[0].data) if replies else {}

    def read_pids(self, pids: list[int], ecu: int | None = None) -> dict[int, object]:
        """Read and decode several PIDs from one ECU (engine ECU by default)."""
        ecu = ecu or self.engine_ecu
        if ecu is None:
            raise ObdError("Not connected")
        raw: dict[int, bytes] = {}
        wanted = [p for p in pids if p in PIDS]
        step = 6 if self.multi_pid else 1
        for i in range(0, len(wanted), step):
            group = wanted[i:i + step]
            got = self._query(ecu, group)
            if step > 1 and not got:
                # Some ECUs don't accept several PIDs in one request
                for p in group:
                    got.update(self._query(ecu, [p]))
                if got:
                    log.info("ECU %X needs one PID per request; switching mode", ecu)
                    self.multi_pid = False
            raw.update(got)
        values = {}
        for pid, data in raw.items():
            try:
                values[pid] = PIDS[pid].value(data)
            except Exception as e:  # never crash the dashboard on a strange value
                values[pid] = f"? ({data.hex(' ')})"
                log.warning("Decode PID %02X failed: %s", pid, e)
        return values
