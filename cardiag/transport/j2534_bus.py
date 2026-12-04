"""CanBus implemented on top of a J2534 device in raw CAN mode.

We use the J2534 'CAN' protocol (raw frames) rather than 'ISO15765', and do the
ISO-TP segmentation ourselves (isotp.py). This works the same on every vendor's
DLL, lets us log every single frame, and makes module scanning (Phase 2) easy.
"""

from __future__ import annotations

import logging
import time
from collections import deque

from ..j2534 import J2534Device, PassThruMessage
from ..j2534 import constants as C
from .can_bus import CanBus, CanFrame, RxFilter

log = logging.getLogger("cardiag.j2534bus")


class J2534CanBus(CanBus):
    def __init__(self, dll_path: str, name: str = "J2534"):
        super().__init__()
        self.description = name
        self.device = J2534Device(dll_path)
        self.device.open()
        try:
            self.version = self.device.read_version()
            log.info("Device versions: %s", self.version)
        except Exception as e:  # not fatal
            self.version = {}
            log.warning("ReadVersion failed: %s", e)
        self.channel = None
        self.filters: list[RxFilter] = []
        self._rx = deque()

    def battery_voltage(self) -> float | None:
        try:
            return self.device.read_battery_voltage()
        except Exception as e:
            log.warning("Battery voltage read failed: %s", e)
            return None

    def _start_filter(self, f: RxFilter, flags: int):
        self.channel.start_filter(
            C.PASS_FILTER,
            f.mask.to_bytes(4, "big"),
            f.pattern.to_bytes(4, "big"),
            tx_flags=flags,
        )
        self.filters.append(f)

    def _add_filters(self, filters):
        flags = C.CAN_29BIT_ID if self.extended else 0
        for f in filters:
            covered = any((f.pattern & old.mask) == (old.pattern & old.mask)
                          and (f.mask & old.mask) == old.mask for old in self.filters)
            if not covered:
                # J2534 allows at least 10 filters per channel
                self._start_filter(f, flags)

    def _open(self, bitrate, extended, filters):
        flags = C.CAN_29BIT_ID if extended else 0
        self.channel = self.device.connect(C.CAN, flags, bitrate)
        self.filters: list[RxFilter] = []
        try:
            for f in filters:
                self._start_filter(f, flags)
            self.channel.clear_rx()
        except Exception:
            self.channel.disconnect()
            self.channel = None
            raise
        self._rx.clear()

    def _close(self):
        if self.channel is not None:
            try:
                self.channel.disconnect()
            finally:
                self.channel = None
        self._rx.clear()

    def shutdown(self):
        try:
            self.close()
        finally:
            self.device.close()

    def _send(self, frame: CanFrame):
        flags = C.CAN_29BIT_ID if frame.extended else 0
        data = frame.can_id.to_bytes(4, "big") + bytes(frame.data)
        self.channel.write([PassThruMessage(C.CAN, data, tx_flags=flags)], timeout_ms=100)

    def _fill(self, timeout_ms: int):
        for m in self.channel.read(self.channel.READ_BATCH, 0) or \
                (self.channel.read(1, timeout_ms) if timeout_ms > 0 else []):
            if m.rx_status & C.TX_MSG_TYPE:      # echo of our own frame
                continue
            if len(m.data) < 4:
                continue
            self._rx.append(CanFrame(
                can_id=int.from_bytes(m.data[:4], "big") & 0x1FFFFFFF,
                data=m.data[4:],
                extended=bool(m.rx_status & C.CAN_29BIT_ID),
                timestamp=time.monotonic(),
            ))

    def _recv(self, timeout: float) -> CanFrame | None:
        if self._rx:
            return self._rx.popleft()
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            remaining = deadline - time.monotonic()
            self._fill(int(remaining * 1000) if remaining > 0 else 0)
            if self._rx:
                return self._rx.popleft()
            if remaining <= 0:
                return None
