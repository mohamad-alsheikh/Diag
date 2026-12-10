"""A pretend car on a pretend CAN bus.

Lets you try the whole program (GUI, codes, live data, module scan, logging)
at your desk with no cable and no car. It behaves like a Toyota-style CAN car
at 500 kbit/s 11-bit, answering with real ISO-TP frames (including multi-frame
answers that need flow control):

  7E0/7E8  engine        OBD2 + KWP-on-CAN
  7E1/7E9  transmission  OBD2 + UDS
  7B0/7B8  ABS / VSC     UDS
  780/788  airbag        KWP-on-CAN
  750/758  main body     UDS, ISO-TP extended addressing (address byte 40)
  7C0/7C8  cluster       present in the brand data but NEVER answers

These modules are made up for testing; their codes and part numbers are fake.
"""

from __future__ import annotations

import math
import random
import time
from collections import deque

from ..obd.dtc import encode_dtc
from ..transport.can_bus import CanBus, CanFrame


def _bitmap(base: int, supported: set[int]) -> bytes:
    v = 0
    for i in range(32):
        if base + i + 1 in supported:
            v |= 1 << (31 - i)
    return v.to_bytes(4, "big")


SIM_VIN = "JTDBR32E720123456"
_UDS_STATUS = {"Stored": 0x09, "Pending": 0x05, "History": 0x20}
_KWP_STATUS = {"Stored": 0x60, "Pending": 0x40, "History": 0x20}
DIAG_SIDS = {0x10, 0x14, 0x18, 0x19, 0x1A, 0x21, 0x22, 0x3E}


class SimDiag:
    """UDS or KWP-on-CAN answers for one pretend module."""

    def __init__(self, protocol: str, codes, clear, ids: dict[int, bytes] | None = None):
        self.protocol = protocol
        self.codes = codes            # function() -> [(code, kind)]
        self.clear = clear            # function() that erases the codes
        self.ids = ids or {}          # UDS DID / KWP identification option -> value
        self.requests: list[bytes] = []

    def handle(self, req: bytes) -> bytes | None:
        self.requests.append(req)
        sid, sub = req[0], (req[1] if len(req) > 1 else None)
        uds = self.protocol == "uds"
        if sid == 0x10:
            if uds and sub is not None and sub & 0x80:
                return None                               # positive reply suppressed
            ok = {0x01, 0x03} if uds else {0x81}
            if sub in ok:
                return bytes([0x50, sub]) + (b"\x00\x32\x01\xF4" if uds else b"")
            return bytes([0x7F, sid, 0x12])
        if sid == 0x3E:
            return None if sub == 0x80 or sub == 0x02 else bytes([0x7E, sub or 0])
        if sid == 0x14:
            self.clear()
            return b"\x54" if uds else b"\x54\xFF\x00"
        if uds and sid == 0x19:
            if sub != 0x02:
                return bytes([0x7F, sid, 0x12])
            out = bytearray(b"\x59\x02\xFF")
            for code, kind in self.codes():
                base, _, ftb = code.partition("-")
                out += encode_dtc(base) + bytes([int(ftb or "0", 16), _UDS_STATUS[kind]])
            return bytes(out)
        if uds and sid == 0x22 and len(req) == 3:
            did = (req[1] << 8) | req[2]
            if did in self.ids:
                return b"\x62" + req[1:3] + self.ids[did]
            return bytes([0x7F, sid, 0x31])
        if not uds and sid == 0x18:
            codes = self.codes()
            out = bytearray([0x58, len(codes)])
            for code, kind in codes:
                out += encode_dtc(code) + bytes([_KWP_STATUS[kind]])
            return bytes(out)
        if not uds and sid == 0x1A and sub in self.ids:
            return bytes([0x5A, sub]) + self.ids[sub]
        if not uds and sid in (0x1A, 0x21):
            return bytes([0x7F, sid, 0x31])
        return bytes([0x7F, sid, 0x11])                  # service not supported


class SimEcu:
    def __init__(self, rx_id, tx_id, name, pids=None, stored=(), pending=(), permanent=(),
                 diag: SimDiag | None = None, ext: int | None = None, obd: bool = True,
                 mute: bool = False):
        self.rx_id, self.tx_id, self.name = rx_id, tx_id, name
        self.pids = pids or {}              # pid -> function() -> bytes
        self.stored, self.pending, self.permanent = list(stored), list(pending), list(permanent)
        self.vin = SIM_VIN
        self.diag = diag                    # UDS / KWP answers (module scan)
        self.ext = ext                      # ISO-TP extended address byte, or None
        self.obd = obd                      # answers OBD2 functional requests (7DF)
        self.mute = mute                    # never answers anything
        self.out_queue: deque[bytes] = deque()   # CFs waiting for flow control

    def supported(self) -> set[int]:
        s = set(self.pids)
        # tell the tester which "support" PIDs exist too
        for base in (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0):
            if any(p > base + 0x20 for p in s):
                s.add(base + 0x20)
        return s

    def handle(self, req: bytes) -> bytes | None:
        sid = req[0]
        if sid in DIAG_SIDS:
            return self.diag.handle(req) if self.diag else bytes([0x7F, sid, 0x11])
        if not self.obd:
            return bytes([0x7F, sid, 0x11])
        if sid == 0x01:
            out = bytearray([0x41])
            for pid in req[1:]:
                if pid in (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0):
                    sup = self.supported()
                    if pid == 0 or pid in sup:
                        out += bytes([pid]) + _bitmap(pid, sup)
                elif pid in self.pids:
                    out += bytes([pid]) + self.pids[pid]()
            return bytes(out) if len(out) > 1 else None  # unsupported -> silent
        if sid in (0x03, 0x07, 0x0A):
            codes = {0x03: self.stored, 0x07: self.pending, 0x0A: self.permanent}[sid]
            return bytes([sid + 0x40, len(codes)]) + b"".join(encode_dtc(c) for c in codes)
        if sid == 0x04:
            self.stored.clear()
            self.pending.clear()
            return b"\x44"
        if sid == 0x09 and len(req) > 1:
            if req[1] == 0x02 and self.vin:
                return b"\x49\x02\x01" + self.vin.encode()
            if req[1] == 0x0A:
                return b"\x49\x0A\x01" + self.name.encode().ljust(20, b"\x00")
            return None
        return bytes([0x7F, sid, 0x11])

    def segment(self, msg: bytes) -> list[bytes]:
        """Return the frames to send now; the rest wait for flow control."""
        prefix = b"" if self.ext is None else bytes([self.ext])
        room = 8 - len(prefix)
        if len(msg) <= room - 1:
            return [prefix + bytes([len(msg)]) + msg]
        n = len(msg)
        first = prefix + bytes([0x10 | (n >> 8), n & 0xFF]) + msg[:room - 2]
        pos, sn = room - 2, 1
        self.out_queue.clear()
        while pos < n:
            self.out_queue.append(prefix + bytes([0x20 | sn]) + msg[pos:pos + room - 1])
            pos += room - 1
            sn = (sn + 1) & 0xF
        return [first]


class SimulatedCanBus(CanBus):
    description = "Simulator (no car)"

    def __init__(self, bitrate: int = 500_000, extended: bool = False,
                 multi_pid_mode: str = "complete", battery_voltage: float = 12.4):
        super().__init__()
        self.car_bitrate, self.car_extended = bitrate, extended
        if multi_pid_mode not in ("complete", "negative", "partial", "malformed"):
            raise ValueError("multi_pid_mode must be complete, negative, partial or malformed")
        self.multi_pid_mode = multi_pid_mode
        self.sim_battery_voltage = battery_voltage
        self.multi_pid_requests = 0
        self.t0 = time.monotonic()
        self._rx: deque[CanFrame] = deque()
        t = self._t
        engine_pids = {
            # the light is on while confirmed codes are stored; Mode 04 turns it off
            0x01: lambda: bytes([(0x80 if self.engine.stored else 0) | len(self.engine.stored),
                                 0x07, 0xE5, 0x00]),
            0x03: lambda: b"\x02\x00",
            0x04: lambda: bytes([int(55 + 20 * math.sin(t() / 3))]),
            0x05: lambda: bytes([40 + min(92, int(60 + t()))]),   # warms up to 92 °C
            0x06: lambda: bytes([128 + random.randint(-6, 6)]),
            0x07: lambda: bytes([128 + 14]),
            0x0B: lambda: bytes([int(35 + 10 * math.sin(t() / 3))]),
            0x0C: lambda: int((780 + 120 * math.sin(t()) + random.randint(-20, 20)) * 4).to_bytes(2, "big"),
            0x0D: lambda: b"\x00",
            0x0E: lambda: bytes([128 + 20 + random.randint(-4, 4)]),
            0x0F: lambda: bytes([40 + 38]),
            0x10: lambda: int(320 + 40 * math.sin(t())).to_bytes(2, "big"),
            0x11: lambda: bytes([38]),
            0x1F: lambda: int(t()).to_bytes(2, "big"),
            0x2F: lambda: bytes([160]),
            0x33: lambda: bytes([100]),
            0x42: lambda: int(14100 + random.randint(-80, 80)).to_bytes(2, "big"),
            0x46: lambda: bytes([40 + 41]),
            0x5C: lambda: bytes([40 + 85]),
            0xA6: lambda: (1234567).to_bytes(4, "big"),         # 123456.7 km
        }
        self.engine = SimEcu(0x7E0, 0x7E8, "ECM-EngineControl", engine_pids,
                             stored=["P0301", "P0171"], pending=["P0420"], permanent=["P0301"])
        self.engine.diag = SimDiag(
            "kwp", lambda: self._obd_codes(self.engine), lambda: self._obd_clear(self.engine),
            {0x90: SIM_VIN.encode()})
        tcm_pids = {0x01: lambda: b"\x01\x00\x00\x00", 0x0D: lambda: b"\x00"}
        self.tcm = SimEcu(0x7E1, 0x7E9, "TCM-TransmissionCtrl", tcm_pids,
                          stored=["P0715"], pending=[], permanent=[])
        self.tcm.vin = None
        self.tcm.diag = SimDiag(
            "uds", lambda: self._obd_codes(self.tcm), lambda: self._obd_clear(self.tcm),
            {0xF187: b"89530-SIM01", 0xF195: b"ECT 1.04"})

        self.abs_codes = [("C1241", "Stored"), ("C0200-1C", "Pending"), ("U0100", "History")]
        self.abs = self._module(0x7B0, 0x7B8, "ABS", "uds", self.abs_codes,
                                {0xF190: SIM_VIN.encode(), 0xF187: b"89540-SIM02",
                                 0xF195: b"VSC 2.31"})
        self.airbag_codes = [("B0100", "Stored"), ("B0103", "Pending"), ("B1650", "History")]
        self.airbag = self._module(0x780, 0x788, "SRS", "kwp", self.airbag_codes,
                                   {0x90: SIM_VIN.encode()})
        self.body_codes = [("B2799", "Stored")]
        self.body = self._module(0x750, 0x758, "MainBody", "uds", self.body_codes,
                                 {0xF190: SIM_VIN.encode(), 0xF195: b"BODY 5.0"}, ext=0x40)
        self.cluster = SimEcu(0x7C0, 0x7C8, "Meter", obd=False, mute=True)
        self.ecus = [self.engine, self.tcm, self.abs, self.airbag, self.body, self.cluster]

    @staticmethod
    def _module(rx, tx, name, protocol, codes: list, ids, ext=None) -> SimEcu:
        diag = SimDiag(protocol, lambda: list(codes), codes.clear, ids)
        return SimEcu(rx, tx, name, diag=diag, ext=ext, obd=False)

    @staticmethod
    def _obd_codes(ecu: SimEcu) -> list[tuple[str, str]]:
        return [(c, "Stored") for c in ecu.stored] + [(c, "Pending") for c in ecu.pending]

    @staticmethod
    def _obd_clear(ecu: SimEcu):
        ecu.stored.clear()
        ecu.pending.clear()

    def _t(self) -> float:
        return time.monotonic() - self.t0

    def battery_voltage(self) -> float | None:
        return round(self.sim_battery_voltage + random.uniform(-0.05, 0.05), 2)

    def _open(self, bitrate, extended, filters):
        self._rx.clear()

    def _close(self):
        self._rx.clear()

    def _car_listens(self) -> bool:
        return self.bitrate == self.car_bitrate and self.extended == self.car_extended

    def _send(self, frame: CanFrame):
        if not self._car_listens() or not frame.data:
            return
        for ecu in self.ecus:
            if ecu.mute:
                continue
            if frame.can_id == 0x7DF:
                if not ecu.obd:
                    continue
            elif frame.can_id != ecu.rx_id:
                continue
            data = bytes(frame.data)
            if ecu.ext is not None and frame.can_id == ecu.rx_id:
                if data[0] != ecu.ext:
                    continue
                data = data[1:]
            if not data:
                continue
            pci = data[0] >> 4
            if pci == 3 and frame.can_id == ecu.rx_id:      # flow control from tester
                while ecu.out_queue:
                    self._reply(ecu, ecu.out_queue.popleft())
            elif pci == 0:
                n = data[0] & 0xF
                req = data[1:1 + n]
                if not req:
                    continue
                if len(req) > 2 and req[0] == 0x01:
                    self.multi_pid_requests += 1
                    if self.multi_pid_mode == "negative":
                        resp = bytes([0x7F, req[0], 0x12])
                    elif self.multi_pid_mode == "partial":
                        resp = ecu.handle(req[:2])
                    elif self.multi_pid_mode == "malformed":
                        resp = b"\x41\x0C"
                    else:
                        resp = ecu.handle(req)
                else:
                    resp = ecu.handle(req)
                if resp is not None:
                    for f in ecu.segment(resp):
                        self._reply(ecu, f)

    def _reply(self, ecu: SimEcu, data: bytes):
        self._rx.append(CanFrame(ecu.tx_id, data + b"\x00" * (8 - len(data)), False))

    def _recv(self, timeout):
        if self._rx:
            return self._rx.popleft()
        if timeout > 0:          # nothing will arrive: behave like a quiet bus
            time.sleep(timeout)
        return None
