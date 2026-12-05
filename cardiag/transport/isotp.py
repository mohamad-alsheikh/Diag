"""ISO 15765-2 (ISO-TP) on top of raw CAN frames.

A diagnostic message can be longer than the 8 bytes of one CAN frame. ISO-TP
splits it up:
  Single Frame (SF)      0x0L + up to 7 bytes            (L = length)
  First Frame (FF)       0x1L LL + 6 bytes               (12-bit length)
  Consecutive Frame (CF) 0x2N + 7 bytes                  (N = sequence 0..F)
  Flow Control (FC)      0x30 BS STmin                   (receiver says "go on")

This module also handles the "several ECUs answer one functional request"
case that OBD2 uses, and the UDS 'response pending' (0x7F xx 0x78) reply.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from threading import Event
from typing import Callable

from .can_bus import CanBus, CanFrame, RxFilter

log = logging.getLogger("cardiag.isotp")

PAD_BYTE = 0x00


class IsoTpError(Exception):
    pass


@dataclass(frozen=True)
class Addressing:
    """How to address ECUs on one bus layout.

    functional_id  - ID for 'everyone listen' requests (OBD2: 0x7DF / 0x18DB33F1)
    is_response    - does this CAN ID carry an ECU's reply?
    request_id_for - given an ECU's reply ID, which ID do we send to (FC / physical)?
    rx_filters     - what the hardware should let through
    """
    name: str
    extended: bool
    functional_id: int
    is_response: Callable[[int], bool]
    request_id_for: Callable[[int], int]
    rx_filters: tuple[RxFilter, ...]
    # ISO 15765-2 "extended addressing": one address byte in front of every
    # frame (e.g. Toyota body ECUs on 0x750 + 0x40). None = normal addressing.
    tx_ext: int | None = None
    rx_ext: int | None = None
    # Bytes per CAN frame. Classic CAN = 8. CAN FD (up to 64) is NOT
    # implemented yet; this is the one place it will plug in.
    frame_len: int = 8


def physical(request_id: int, response_id: int, extended: bool = False,
             tx_ext: int | None = None, rx_ext: int | None = None) -> Addressing:
    """Addressing for talking to ONE module (UDS / KWP module scan)."""
    mask = 0x1FFFFFFF if extended else 0x7FF
    return Addressing(
        name=f"{request_id:X}/{response_id:X}" + (f" ext {tx_ext:02X}" if tx_ext is not None else ""),
        extended=extended,
        functional_id=request_id,          # never used for functional requests
        is_response=lambda cid: cid == response_id,
        request_id_for=lambda cid: request_id,
        rx_filters=(RxFilter(pattern=response_id, mask=mask),),
        tx_ext=tx_ext,
        rx_ext=rx_ext if rx_ext is not None else tx_ext,
    )


OBD_11BIT = Addressing(
    name="11-bit (7DF / 7E8-7EF)",
    extended=False,
    functional_id=0x7DF,
    is_response=lambda cid: 0x7E8 <= cid <= 0x7EF,
    request_id_for=lambda cid: cid - 8,
    rx_filters=(RxFilter(pattern=0x7E8, mask=0x7F8),),
)

OBD_29BIT = Addressing(
    name="29-bit (18DB33F1 / 18DAF1xx)",
    extended=True,
    functional_id=0x18DB33F1,
    is_response=lambda cid: (cid & 0x1FFFFF00) == 0x18DAF100,
    request_id_for=lambda cid: 0x18DA00F1 | ((cid & 0xFF) << 8),
    rx_filters=(RxFilter(pattern=0x18DAF100, mask=0x1FFFFF00),),
)


@dataclass
class EcuResponse:
    ecu_id: int          # CAN ID the ECU answered from (e.g. 0x7E8)
    data: bytes          # complete reassembled payload

    @property
    def is_negative(self) -> bool:
        return len(self.data) >= 3 and self.data[0] == 0x7F

    @property
    def nrc(self) -> int | None:
        return self.data[2] if self.is_negative else None


def _pad(data: bytes, frame_len: int = 8) -> bytes:
    return bytes(data) + bytes([PAD_BYTE]) * (frame_len - len(data))


def _stmin_seconds(b: int) -> float:
    if b <= 0x7F:
        return b / 1000.0
    if 0xF1 <= b <= 0xF9:
        return (b - 0xF0) / 10000.0
    return 0.127


class _RxState:
    def __init__(self, total: int, first: bytes):
        self.total = total
        self.buf = bytearray(first)
        self.next_sn = 1


class IsoTp:
    def __init__(self, bus: CanBus, addressing: Addressing):
        self.bus = bus
        self.addr = addressing
        self.tx_prefix = b"" if addressing.tx_ext is None else bytes([addressing.tx_ext])
        # bytes left for PCI + data in one frame (7 with normal addressing)
        self.room = addressing.frame_len - len(self.tx_prefix)

    # ------------------------------------------------------------------
    def _frame(self, can_id: int, data: bytes) -> CanFrame:
        return CanFrame(can_id, _pad(self.tx_prefix + data, self.addr.frame_len),
                        self.addr.extended)

    def _strip(self, data: bytes) -> bytes | None:
        """Remove the extended-address byte of a received frame; None = not for us."""
        if self.addr.rx_ext is None:
            return bytes(data)
        if not data or data[0] != self.addr.rx_ext:
            return None
        return bytes(data[1:])

    def _send_payload(self, tx_id: int, payload: bytes, expect_fc_from: int | None):
        n = len(payload)
        room = self.room
        if n <= room - 1:
            self.bus.send(self._frame(tx_id, bytes([n]) + payload))
            return
        if expect_fc_from is None:
            raise IsoTpError("Multi-frame requests need physical addressing")
        if n > 0xFFF:
            raise IsoTpError("Payload too long")
        first = room - 2
        self.bus.send(self._frame(tx_id, bytes([0x10 | (n >> 8), n & 0xFF]) + payload[:first]))
        pos, sn = first, 1
        while pos < n:
            bs, stmin = self._wait_fc(expect_fc_from)
            sent_in_block = 0
            while pos < n and (bs == 0 or sent_in_block < bs):
                if stmin:
                    time.sleep(stmin)
                self.bus.send(self._frame(tx_id, bytes([0x20 | sn]) + payload[pos:pos + room - 1]))
                pos += room - 1
                sn = (sn + 1) & 0x0F
                sent_in_block += 1

    def _wait_fc(self, from_id: int) -> tuple[int, float]:
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            f = self.bus.recv(deadline - time.monotonic())
            if f is None or f.can_id != from_id or not f.data:
                continue
            data = self._strip(f.data)
            if not data or data[0] >> 4 != 3:
                continue
            status = data[0] & 0x0F
            if status == 0:      # clear to send
                return data[1], _stmin_seconds(data[2])
            if status == 1:      # wait
                deadline = time.monotonic() + 1.0
                continue
            raise IsoTpError(f"ECU {from_id:X} refused message (flow control overflow)")
        raise IsoTpError(f"No flow control from {from_id:X}")

    # ------------------------------------------------------------------
    def request(self, payload: bytes, ecu_id: int | None = None,
                timeout: float = 1.0, settle: float = 0.12,
                pending_timeout: float = 5.0,
                cancel_event: Event | None = None) -> list[EcuResponse]:
        """Send a request and collect the answers.

        ecu_id=None   -> functional request (all ECUs), wait 'settle' seconds of
                         silence after the last answer to catch slow ECUs.
        ecu_id=0x7E8  -> physical request to that one ECU (reply ID given).
        """
        if cancel_event is not None and cancel_event.is_set():
            return []
        self.bus.flush_rx()
        if ecu_id is None:
            tx_id, fc_from = self.addr.functional_id, None
        else:
            tx_id, fc_from = self.addr.request_id_for(ecu_id), ecu_id
        log.info("REQ %X: %s", tx_id, payload.hex(" ").upper())
        self._send_payload(tx_id, payload, fc_from)

        sid = payload[0] if payload else None
        partial: dict[int, _RxState] = {}
        done: list[EcuResponse] = []
        pending: set[int] = set()
        now = time.monotonic()
        deadline = now + timeout

        while True:
            if cancel_event is not None and cancel_event.is_set():
                break
            now = time.monotonic()
            if now >= deadline:
                break
            wait = deadline - now
            if cancel_event is not None:
                wait = min(wait, 0.05)
            f = self.bus.recv(wait)
            if f is None:
                if cancel_event is None:
                    break
                continue
            cid = f.can_id
            if not self.addr.is_response(cid) or not f.data:
                continue
            if ecu_id is not None and cid != ecu_id:
                continue
            data = self._strip(f.data)
            if not data:
                continue
            pci = data[0] >> 4
            if pci == 0:
                length = data[0] & 0x0F
                if length == 0 or length > len(data) - 1:
                    continue
                msg = bytes(data[1:1 + length])
            elif pci == 1:
                if len(data) < 2:
                    continue
                total = ((data[0] & 0x0F) << 8) | data[1]
                partial[cid] = _RxState(total, data[2:])
                # Flow control: send everything, no gaps
                self.bus.send(self._frame(self.addr.request_id_for(cid), bytes([0x30, 0x00, 0x00])))
                deadline = max(deadline, time.monotonic() + 1.0)
                continue
            elif pci == 2:
                st = partial.get(cid)
                if st is None:
                    continue
                sn = data[0] & 0x0F
                if sn != st.next_sn:
                    log.warning("ECU %X: sequence error (got %d, want %d), dropping", cid, sn, st.next_sn)
                    del partial[cid]
                    continue
                st.buf += data[1:]
                st.next_sn = (sn + 1) & 0x0F
                deadline = max(deadline, time.monotonic() + 1.0)
                if len(st.buf) < st.total:
                    continue
                msg = bytes(st.buf[:st.total])
                del partial[cid]
            else:
                continue

            # A complete message arrived from 'cid'
            if len(msg) >= 3 and msg[0] == 0x7F and msg[1] == sid and msg[2] == 0x78:
                log.info("ECU %X: response pending (0x78)", cid)
                pending.add(cid)
                deadline = time.monotonic() + pending_timeout
                continue
            pending.discard(cid)
            log.info("RESP %X: %s", cid, msg.hex(" ").upper())
            done.append(EcuResponse(cid, msg))

            if ecu_id is not None:
                break
            if not partial and not pending:
                # wait a little longer in case another ECU is still answering
                deadline = time.monotonic() + settle
        if partial:
            for cid in partial:
                log.warning("ECU %X: incomplete multi-frame reply", cid)
        return done
