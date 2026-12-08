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

ODOMETER_PID = 0xA6
MAX_ODOMETER_KM = 10_000_000       # a larger value is a bad reply, not a reading

log = logging.getLogger("cardiag.obd")


class ObdError(Exception):
    """An OBD problem. 'key' names a translated message (errors.<key>) for the UI."""
    default_key: str | None = None

    def __init__(self, message: str = "", key: str | None = None):
        super().__init__(message)
        self.key = key or self.default_key


class ObdCommunicationError(ObdError):
    """The vehicle stopped answering diagnostic requests."""
    default_key = "connection_lost"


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

# Usual role of each OBD2 reply address (ISO 15765-4). Used when the module
# does not report its own name.
_ROLES_11 = {0x7E8: "engine", 0x7E9: "transmission", 0x7EA: "hybrid"}
_ROLES_29 = {0x10: "engine", 0x18: "transmission"}
_ROLE_NAMES = {"engine": "Engine (ECM)", "transmission": "Transmission (TCM)",
               "hybrid": "Hybrid / other"}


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
            "and that the car uses CAN (most cars from 2008 onward do).", key="no_answer")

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
            raise ObdError("Not connected", key="not_connected")
        return self.isotp

    # ------------------------------------------------------------------ helpers
    def ecu_role(self, ecu_id: int) -> str | None:
        """'engine', 'transmission', 'hybrid' or None, from the reply address."""
        if self.protocol and self.protocol.addressing.extended:
            return _ROLES_29.get(ecu_id & 0xFF)
        return _ROLES_11.get(ecu_id)

    def ecu_label(self, ecu_id: int) -> str:
        name = self.ecu_names.get(ecu_id)
        if not name:
            name = _ROLE_NAMES.get(self.ecu_role(ecu_id), "ECU")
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

    def read_odometer(self) -> float | None:
        """Odometer in km (Mode 01 PID A6), from the first module that says it
        supports that PID; None if none does. Read only. Needs read_supported_pids()
        first. Brand-specific odometer reading is not done here."""
        for ecu in sorted(e for e, pids in self.supported.items() if ODOMETER_PID in pids):
            value = self.read_pids([ODOMETER_PID], ecu=ecu).get(ODOMETER_PID)
            if isinstance(value, (int, float)) and 0 <= value < MAX_ODOMETER_KM:
                return value
        return None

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

    def connection_check(self, timeout: float = 0.3) -> bool:
        """Send a quick Mode 01 PID 00 request to confirm an ECU still answers."""
        iso = self._require()
        replies = self._positive(iso.request(b"\x01\x00", timeout=timeout, settle=0.05), 0x01)
        return any(len(reply.data) >= 2 and reply.data[:2] == b"\x41\x00"
                   for reply in replies)

    # ------------------------------------------------------------------ DTCs
    def read_dtcs(self) -> list[Dtc]:
        iso = self._require()
        out: list[Dtc] = []
        received = False
        positive_received = False
        negative_received = False
        for mode, kind in ((0x03, "Stored"), (0x07, "Pending"), (0x0A, "Permanent")):
            replies = iso.request(bytes([mode]), timeout=1.0)
            received = received or bool(replies)
            positive = self._positive(replies, mode)
            positive_received = positive_received or bool(positive)
            negative_received = negative_received or any(r.is_negative for r in replies)
            for r in positive:
                for code in parse_dtc_response(r.data):
                    out.append(Dtc(code, kind, r.ecu_id, self.ecu_label(r.ecu_id)))
        if not received:
            raise ObdCommunicationError("No ECU responded while reading fault codes.",
                                        key="codes_no_response")
        if not positive_received and negative_received:
            raise ObdError("ECU refused to report its fault codes.", key="codes_refused")
        return out

    def clear_dtcs(self) -> dict[int, str]:
        """Mode 04. Returns {ecu: 'OK' or reason}. Ignition ON, engine OFF."""
        iso = self._require()
        result = {}
        for r in iso.request(b"\x04", timeout=2.0, settle=0.3):
            if r.data[:1] == b"\x44":
                result[r.ecu_id] = "OK"
            elif r.is_negative:
                result[r.ecu_id] = f"NRC:{r.nrc:02X}"
        return result

    # ------------------------------------------------------------------ live data
    def _parse_mode01(self, data: bytes) -> tuple[dict[int, bytes], bool]:
        out = {}
        if len(data) < 2 or data[0] != 0x41:
            return out, False
        i = 1
        while i < len(data):
            p = PIDS.get(data[i])
            if p is None or data[i] in out or i + 1 + p.size > len(data):
                return out, False
            out[data[i]] = data[i + 1:i + 1 + p.size]
            i += 1 + p.size
        return out, i == len(data)

    def _query(self, ecu: int, pids: list[int], cancel_event=None) -> tuple[dict[int, bytes], str]:
        """Ask one ECU for some PIDs.

        Returns (values, status) where status is
          "ok"     - a complete, well-formed answer with every PID asked for
          "silent" - no answer at all (a lost frame, or the car went away)
          "bad"    - the ECU answered, but negatively, partially or garbled
        Only "bad" says anything about what the ECU can handle.
        """
        iso = self._require()
        replies = iso.request(bytes([0x01, *pids]), ecu_id=ecu, timeout=0.5,
                              cancel_event=cancel_event)
        if not replies:
            return {}, "silent"
        if any(r.is_negative for r in replies):
            return {}, "bad"
        parsed: dict[int, bytes] = {}
        complete = len(replies) == 1
        for reply in replies:
            values, well_formed = self._parse_mode01(reply.data)
            parsed.update(values)
            complete = complete and well_formed
        return parsed, "ok" if complete and set(parsed) == set(pids) else "bad"

    def read_pids(self, pids: list[int], ecu: int | None = None,
                  cancel_event=None) -> dict[int, object]:
        """Read and decode several PIDs from one ECU (engine ECU by default)."""
        ecu = ecu or self.engine_ecu
        if ecu is None:
            raise ObdError("Not connected", key="not_connected")
        raw: dict[int, bytes] = {}
        wanted = list(dict.fromkeys(p for p in pids if p in PIDS))
        position = 0
        missed_single = 0
        while position < len(wanted):
            if cancel_event is not None and cancel_event.is_set():
                break
            remaining = len(wanted) - position
            group = (wanted[position:position + min(6, remaining)]
                     if self.multi_pid and remaining > 1 else [wanted[position]])
            if len(group) == 1:
                got, _ = self._query(ecu, group, cancel_event)
                raw.update(got)
                missed_single = 0 if got else missed_single + 1
                position += 1
                if missed_single >= 3:
                    break
                continue

            got, status = self._query(ecu, group, cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                break
            if status == "ok":
                raw.update(got)
                position += len(group)
                continue
            if status == "silent":
                # No answer is not proof the ECU dislikes multi-PID requests:
                # it is usually one lost frame or a lost connection. Keep
                # multi-PID mode, end this cycle and let the caller count it
                # as a missed cycle (the live loop checks the link).
                log.info("ECU %X did not answer a multi-PID request; ending this cycle", ecu)
                break

            self.multi_pid = False
            log.info("ECU %X returned a negative, partial or malformed multi-PID reply; "
                     "using single-PID requests for this session", ecu)
            fallback = {}
            missed_fallback = 0
            for pid in group:
                if cancel_event is not None and cancel_event.is_set():
                    break
                values, _ = self._query(ecu, [pid], cancel_event)
                fallback.update(values)
                missed_fallback = 0 if values else missed_fallback + 1
                if missed_fallback >= 3:
                    break
            raw.update(fallback)
            position += len(group)
            # Avoid issuing the rest of a large live-data selection after a
            # whole fallback group gets no reply (likely cable/vehicle loss).
            if not fallback and not (cancel_event is not None and cancel_event.is_set()):
                break
        values = {}
        for pid, data in raw.items():
            try:
                values[pid] = PIDS[pid].value(data)
            except Exception as e:  # never crash the dashboard on a strange value
                values[pid] = f"? ({data.hex(' ')})"
                log.warning("Decode PID %02X failed: %s", pid, e)
        return values
