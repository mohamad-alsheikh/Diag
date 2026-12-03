"""Thin Python wrapper around a vendor's J2534 (v04.04) Windows DLL.

Every J2534 device (Tactrix OpenPort, CarDAQ, Mongoose, VCX, ...) ships a DLL
that exports the same ten functions. We load that DLL with ctypes and call
those functions, so the rest of the program never cares which device is used.

Important: a 32-bit DLL can only be loaded by 32-bit Python, and a 64-bit DLL
only by 64-bit Python. See registry.py for a helper that checks this.
"""

from __future__ import annotations

import ctypes
import logging
import os
from ctypes import POINTER, byref, c_char, c_ulong, c_void_p
from dataclasses import dataclass

from . import constants as C

log = logging.getLogger("cardiag.j2534")


class PASSTHRU_MSG(ctypes.Structure):
    _fields_ = [
        ("ProtocolID", c_ulong),
        ("RxStatus", c_ulong),
        ("TxFlags", c_ulong),
        ("Timestamp", c_ulong),
        ("DataSize", c_ulong),
        ("ExtraDataIndex", c_ulong),
        ("Data", ctypes.c_ubyte * C.PASSTHRU_MSG_DATA_SIZE),
    ]


class SCONFIG(ctypes.Structure):
    _fields_ = [("Parameter", c_ulong), ("Value", c_ulong)]


class SCONFIG_LIST(ctypes.Structure):
    _fields_ = [("NumOfParams", c_ulong), ("ConfigPtr", POINTER(SCONFIG))]


@dataclass
class PassThruMessage:
    """A message read from / written to the device, as plain Python data."""
    protocol_id: int
    data: bytes
    rx_status: int = 0
    tx_flags: int = 0
    timestamp: int = 0  # microseconds, device clock


class J2534Error(Exception):
    def __init__(self, func: str, code: int, detail: str = ""):
        self.func = func
        self.code = code
        self.detail = detail
        name = C.ERROR_NAMES.get(code, f"0x{code:02X}")
        msg = f"{func} failed: {name}"
        if detail:
            msg += f" ({detail})"
        super().__init__(msg)


class J2534Dll:
    """Loads the DLL and declares the function signatures."""

    def __init__(self, dll_path: str):
        self.path = dll_path
        folder = os.path.dirname(dll_path)
        if folder and os.path.isdir(folder) and hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(folder)
            except OSError:
                pass
        try:
            self._dll = ctypes.WinDLL(dll_path)
        except OSError as e:
            raise OSError(
                f"Could not load J2534 DLL '{dll_path}': {e}. "
                "If the error mentions 'not a valid Win32 application' (WinError 193), "
                "your Python is 64-bit but the DLL is 32-bit (or the other way round)."
            ) from e

        d = self._dll
        ul, pul = c_ulong, POINTER(c_ulong)
        pmsg = POINTER(PASSTHRU_MSG)

        def fn(name, args):
            f = getattr(d, name)
            f.argtypes = args
            f.restype = ctypes.c_long
            return f

        self.PassThruOpen = fn("PassThruOpen", [c_void_p, pul])
        self.PassThruClose = fn("PassThruClose", [ul])
        self.PassThruConnect = fn("PassThruConnect", [ul, ul, ul, ul, pul])
        self.PassThruDisconnect = fn("PassThruDisconnect", [ul])
        self.PassThruReadMsgs = fn("PassThruReadMsgs", [ul, pmsg, pul, ul])
        self.PassThruWriteMsgs = fn("PassThruWriteMsgs", [ul, pmsg, pul, ul])
        self.PassThruStartMsgFilter = fn(
            "PassThruStartMsgFilter", [ul, ul, pmsg, pmsg, pmsg, pul])
        self.PassThruStopMsgFilter = fn("PassThruStopMsgFilter", [ul, ul])
        self.PassThruIoctl = fn("PassThruIoctl", [ul, ul, c_void_p, c_void_p])
        self.PassThruReadVersion = fn(
            "PassThruReadVersion", [ul, POINTER(c_char), POINTER(c_char), POINTER(c_char)])
        self.PassThruGetLastError = fn("PassThruGetLastError", [POINTER(c_char)])

    def last_error(self) -> str:
        buf = ctypes.create_string_buffer(256)
        try:
            self.PassThruGetLastError(buf)
            return buf.value.decode("ascii", "replace").strip()
        except Exception:
            return ""

    def check(self, func: str, code: int, ok=(C.STATUS_NOERROR,)):
        if code not in ok:
            raise J2534Error(func, code, self.last_error())
        return code


def _to_struct(msg: PassThruMessage) -> PASSTHRU_MSG:
    s = PASSTHRU_MSG()
    s.ProtocolID = msg.protocol_id
    s.TxFlags = msg.tx_flags
    s.DataSize = len(msg.data)
    s.ExtraDataIndex = len(msg.data)
    ctypes.memmove(s.Data, msg.data, len(msg.data))
    return s


class J2534Device:
    """One opened J2534 interface (e.g. your OpenPort cable)."""

    def __init__(self, dll_path: str):
        self.dll = J2534Dll(dll_path)
        self.device_id: int | None = None

    # -- device level -------------------------------------------------
    def open(self):
        dev = c_ulong(0)
        code = self.dll.PassThruOpen(None, byref(dev))
        self.dll.check("PassThruOpen", code)
        self.device_id = dev.value
        log.info("PassThruOpen OK, device id %d", self.device_id)

    def close(self):
        if self.device_id is not None:
            device_id, self.device_id = self.device_id, None
            code = self.dll.PassThruClose(device_id)
            level = logging.INFO if code == C.STATUS_NOERROR else logging.WARNING
            log.log(level, "PassThruClose -> %s", C.ERROR_NAMES.get(code, code))

    def read_version(self) -> dict:
        fw = ctypes.create_string_buffer(80)
        dll = ctypes.create_string_buffer(80)
        api = ctypes.create_string_buffer(80)
        code = self.dll.PassThruReadVersion(self.device_id, fw, dll, api)
        self.dll.check("PassThruReadVersion", code)
        return {
            "firmware": fw.value.decode("ascii", "replace"),
            "dll": dll.value.decode("ascii", "replace"),
            "api": api.value.decode("ascii", "replace"),
        }

    def read_battery_voltage(self) -> float:
        """Voltage on OBD pin 16, in volts."""
        mv = c_ulong(0)
        code = self.dll.PassThruIoctl(self.device_id, C.READ_VBATT, None, byref(mv))
        self.dll.check("PassThruIoctl(READ_VBATT)", code)
        return mv.value / 1000.0

    def connect(self, protocol_id: int, flags: int, baudrate: int) -> "J2534Channel":
        ch = c_ulong(0)
        code = self.dll.PassThruConnect(self.device_id, protocol_id, flags, baudrate, byref(ch))
        self.dll.check("PassThruConnect", code)
        log.info("PassThruConnect %s flags=0x%X baud=%d -> channel %d",
                 C.PROTOCOL_NAMES.get(protocol_id, protocol_id), flags, baudrate, ch.value)
        return J2534Channel(self, ch.value, protocol_id)

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()


class J2534Channel:
    """One logical channel (e.g. CAN at 500 kbit/s) on an opened device."""

    READ_BATCH = 32

    def __init__(self, device: J2534Device, channel_id: int, protocol_id: int):
        self.device = device
        self.dll = device.dll
        self.channel_id = channel_id
        self.protocol_id = protocol_id
        self._rx_buf = (PASSTHRU_MSG * self.READ_BATCH)()

    def disconnect(self):
        if self.channel_id is not None:
            channel_id, self.channel_id = self.channel_id, None
            code = self.dll.PassThruDisconnect(channel_id)
            level = logging.INFO if code == C.STATUS_NOERROR else logging.WARNING
            log.log(level, "PassThruDisconnect -> %s", C.ERROR_NAMES.get(code, code))

    def write(self, msgs: list[PassThruMessage], timeout_ms: int = 100) -> int:
        arr = (PASSTHRU_MSG * len(msgs))(*[_to_struct(m) for m in msgs])
        n = c_ulong(len(msgs))
        code = self.dll.PassThruWriteMsgs(self.channel_id, arr, byref(n), timeout_ms)
        self.dll.check("PassThruWriteMsgs", code)
        return n.value

    def read(self, max_msgs: int = 1, timeout_ms: int = 0) -> list[PassThruMessage]:
        """Read up to max_msgs. Returns [] if nothing arrived before the timeout."""
        max_msgs = max(1, min(max_msgs, self.READ_BATCH))
        n = c_ulong(max_msgs)
        code = self.dll.PassThruReadMsgs(self.channel_id, self._rx_buf, byref(n), timeout_ms)
        self.dll.check("PassThruReadMsgs", code,
                       ok=(C.STATUS_NOERROR, C.ERR_TIMEOUT, C.ERR_BUFFER_EMPTY))
        out = []
        for i in range(n.value):
            m = self._rx_buf[i]
            size = min(m.DataSize, C.PASSTHRU_MSG_DATA_SIZE)
            out.append(PassThruMessage(
                protocol_id=m.ProtocolID,
                data=bytes(m.Data[:size]),
                rx_status=m.RxStatus,
                tx_flags=m.TxFlags,
                timestamp=m.Timestamp,
            ))
        return out

    def start_filter(self, filter_type: int, mask: bytes, pattern: bytes,
                     flow_control: bytes | None = None, tx_flags: int = 0) -> int:
        def mk(data):
            return _to_struct(PassThruMessage(self.protocol_id, data, tx_flags=tx_flags))
        m, p = mk(mask), mk(pattern)
        fc = mk(flow_control) if flow_control is not None else None
        fid = c_ulong(0)
        code = self.dll.PassThruStartMsgFilter(
            self.channel_id, filter_type, byref(m), byref(p),
            byref(fc) if fc is not None else None, byref(fid))
        self.dll.check("PassThruStartMsgFilter", code)
        log.info("Filter %d type=%d mask=%s pattern=%s", fid.value, filter_type,
                 mask.hex(" "), pattern.hex(" "))
        return fid.value

    def clear_filters(self):
        self._ioctl_simple(C.CLEAR_MSG_FILTERS)

    def clear_rx(self):
        self._ioctl_simple(C.CLEAR_RX_BUFFER)

    def clear_tx(self):
        self._ioctl_simple(C.CLEAR_TX_BUFFER)

    def set_config(self, param: int, value: int):
        cfg = SCONFIG(param, value)
        lst = SCONFIG_LIST(1, ctypes.pointer(cfg))
        code = self.dll.PassThruIoctl(self.channel_id, C.SET_CONFIG, byref(lst), None)
        self.dll.check("PassThruIoctl(SET_CONFIG)", code)

    def _ioctl_simple(self, ioctl_id: int):
        code = self.dll.PassThruIoctl(self.channel_id, ioctl_id, None, None)
        self.dll.check(f"PassThruIoctl(0x{ioctl_id:02X})", code)
