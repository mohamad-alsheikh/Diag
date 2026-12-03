"""A pretend car on a pretend CAN bus.

Lets you try the whole program (GUI, codes, live data, logging) at your desk
with no cable and no car. It behaves like a real CAN car at 500 kbit/s 11-bit:
an engine ECU (7E0/7E8) and a transmission ECU (7E1/7E9), answering with real
ISO-TP frames, including multi-frame answers that need flow control.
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


class SimEcu:
    def __init__(self, rx_id, tx_id, name, pids, stored, pending, permanent):
        self.rx_id, self.tx_id, self.name = rx_id, tx_id, name
        self.pids = pids                    # pid -> function() -> bytes
        self.stored, self.pending, self.permanent = stored, pending, permanent
        self.vin = "JTDBR32E720123456"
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
        if len(msg) <= 7:
            return [bytes([len(msg)]) + msg]
        n = len(msg)
        first = bytes([0x10 | (n >> 8), n & 0xFF]) + msg[:6]
        pos, sn = 6, 1
        self.out_queue.clear()
        while pos < n:
            self.out_queue.append(bytes([0x20 | sn]) + msg[pos:pos + 7])
            pos += 7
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
            0x01: lambda: bytes([0x80 | len(self.engine.stored), 0x07, 0xE5, 0x00]),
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
        }
        self.engine = SimEcu(0x7E0, 0x7E8, "ECM-EngineControl", engine_pids,
                             stored=["P0301", "P0171"], pending=["P0420"], permanent=["P0301"])
        tcm_pids = {0x01: lambda: b"\x01\x00\x00\x00", 0x0D: lambda: b"\x00"}
        self.tcm = SimEcu(0x7E1, 0x7E9, "TCM-TransmissionCtrl", tcm_pids,
                          stored=["P0715"], pending=[], permanent=[])
        self.tcm.vin = None
        self.ecus = [self.engine, self.tcm]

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
        pci = frame.data[0] >> 4
        for ecu in self.ecus:
            if frame.can_id not in (0x7DF, ecu.rx_id):
                continue
            if pci == 3 and frame.can_id == ecu.rx_id:      # flow control from tester
                while ecu.out_queue:
                    self._reply(ecu, ecu.out_queue.popleft())
            elif pci == 0:
                n = frame.data[0] & 0xF
                req = bytes(frame.data[1:1 + n])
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
