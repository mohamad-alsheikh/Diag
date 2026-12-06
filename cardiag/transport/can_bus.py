"""Raw CAN frame interface.

Everything above this layer (ISO-TP, OBD2, later UDS) only talks to a CanBus.
There are two implementations:
  * J2534CanBus      - a real J2534 cable (j2534_bus.py)
  * SimulatedCanBus  - a fake car for testing at the desk (cardiag/sim)

Every frame sent or received is written to the 'cardiag.traffic' logger,
which ends up in the session log file (see cardiag/applog.py).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

traffic_log = logging.getLogger("cardiag.traffic")


@dataclass
class CanFrame:
    can_id: int
    data: bytes
    extended: bool = False
    timestamp: float = field(default_factory=time.monotonic)

    def __str__(self):
        cid = f"{self.can_id:08X}" if self.extended else f"{self.can_id:03X}"
        return f"{cid} [{len(self.data)}] {self.data.hex(' ').upper()}"


@dataclass(frozen=True)
class RxFilter:
    """Accept frames where (can_id & mask) == (pattern & mask)."""
    pattern: int
    mask: int


class CanBus:
    """Base class. Subclasses implement _open/_close/_send/_recv."""

    description = "CAN bus"

    def __init__(self):
        self.is_open = False
        self.bitrate = 0
        self.extended = False

    def open(self, bitrate: int, extended: bool, filters: list[RxFilter]):
        self._open(bitrate, extended, filters)
        self.is_open = True
        self.bitrate = bitrate
        self.extended = extended
        traffic_log.info("--- CAN open %d bit/s, %s IDs ---",
                         bitrate, "29-bit" if extended else "11-bit")

    def close(self):
        if self.is_open:
            try:
                self._close()
            finally:
                self.is_open = False
                traffic_log.info("--- CAN closed ---")

    def shutdown(self):
        """Close the bus and release the hardware completely."""
        self.close()

    def send(self, frame: CanFrame):
        traffic_log.info("TX %s", frame)
        self._send(frame)

    def recv(self, timeout: float) -> CanFrame | None:
        frame = self._recv(timeout)
        if frame is not None:
            traffic_log.info("RX %s", frame)
        return frame

    def flush_rx(self):
        """Throw away anything already waiting (old replies)."""
        while self._recv(0) is not None:
            pass

    def battery_voltage(self) -> float | None:
        return None

    def add_rx_filters(self, filters: list[RxFilter]):
        """Let more reply IDs through on the open bus (module scan: 7B8, 788 ...).
        A filter that an earlier one already covers is skipped."""
        if not self.is_open:
            raise RuntimeError("Bus is not open")
        self._add_filters(filters)

    # -- to implement --
    def _add_filters(self, filters: list[RxFilter]):
        """Default: the bus passes everything (the simulator)."""
    def _open(self, bitrate: int, extended: bool, filters: list[RxFilter]):
        raise NotImplementedError

    def _close(self):
        raise NotImplementedError

    def _send(self, frame: CanFrame):
        raise NotImplementedError

    def _recv(self, timeout: float) -> CanFrame | None:
        raise NotImplementedError
