"""Find the J2534 devices installed on this Windows PC.

When you install a vendor's driver (e.g. Tactrix OpenPort 2.0 drivers), it
registers itself under HKLM\\SOFTWARE\\PassThruSupport.04.04. 32-bit drivers
live in the 32-bit view of the registry (WOW6432Node), 64-bit drivers in the
64-bit view. We read both and say which ones this Python can actually load.
"""

from __future__ import annotations

import os
import struct
import sys
from dataclasses import dataclass, field

PYTHON_BITS = struct.calcsize("P") * 8
REG_PATH = r"SOFTWARE\PassThruSupport.04.04"


@dataclass
class J2534DeviceInfo:
    name: str
    vendor: str
    dll_path: str
    registry_view: str          # "32-bit" or "64-bit"
    dll_bits: int | None        # 32, 64, or None if the file is missing/unreadable
    protocols: list[str] = field(default_factory=list)

    @property
    def loadable(self) -> bool:
        return self.dll_bits == PYTHON_BITS

    @property
    def problem(self) -> str:
        if self.dll_bits is None:
            return f"DLL file not found: {self.dll_path}"
        if self.dll_bits != PYTHON_BITS:
            return (f"DLL is {self.dll_bits}-bit but this Python is {PYTHON_BITS}-bit. "
                    f"Install {self.dll_bits}-bit Python to use this device.")
        return ""

    def label(self) -> str:
        return f"{self.name} ({self.vendor}, {self.dll_bits or '?'}-bit)"


def dll_bitness(path: str) -> int | None:
    """Read the PE header of a DLL and return 32 or 64."""
    try:
        with open(path, "rb") as f:
            if f.read(2) != b"MZ":
                return None
            f.seek(0x3C)
            pe_offset = struct.unpack("<I", f.read(4))[0]
            f.seek(pe_offset)
            if f.read(4) != b"PE\0\0":
                return None
            machine = struct.unpack("<H", f.read(2))[0]
    except OSError:
        return None
    return {0x014C: 32, 0x8664: 64, 0xAA64: 64}.get(machine)


def _resolve(path: str) -> str:
    """Drivers sometimes register a bare file name; look in the system folders."""
    path = os.path.expandvars(path)
    if os.path.isabs(path) and os.path.exists(path):
        return path
    windir = os.environ.get("WINDIR", r"C:\Windows")
    for folder in ("SysWOW64", "System32"):
        cand = os.path.join(windir, folder, os.path.basename(path))
        if os.path.exists(cand):
            return cand
    return path


def list_devices() -> list[J2534DeviceInfo]:
    if sys.platform != "win32":
        return []
    import winreg

    found: dict[str, J2534DeviceInfo] = {}
    views = [("32-bit", winreg.KEY_WOW64_32KEY), ("64-bit", winreg.KEY_WOW64_64KEY)]
    for view_name, view_flag in views:
        try:
            root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, REG_PATH, 0,
                                  winreg.KEY_READ | view_flag)
        except OSError:
            continue
        with root:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view_flag) as k:
                        vals = {}
                        j = 0
                        while True:
                            try:
                                n, v, _ = winreg.EnumValue(k, j)
                            except OSError:
                                break
                            vals[n] = v
                            j += 1
                except OSError:
                    continue
                lib = vals.get("FunctionLibrary")
                if not lib:
                    continue
                dll = _resolve(str(lib))
                protos = [p for p in ("CAN", "ISO15765", "ISO14230", "ISO9141",
                                      "J1850VPW", "J1850PWM")
                          if vals.get(p) in (1, "1")]
                info = J2534DeviceInfo(
                    name=str(vals.get("Name", sub)),
                    vendor=str(vals.get("Vendor", "")),
                    dll_path=dll,
                    registry_view=view_name,
                    dll_bits=dll_bitness(dll),
                    protocols=protos,
                )
                found.setdefault(dll.lower(), info)
    return list(found.values())
