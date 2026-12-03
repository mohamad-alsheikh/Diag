"""Command-line test tool. Good for the very first test on a car.

    python -m cardiag.probe --list        show installed J2534 devices
    python -m cardiag.probe               use the first usable device
    python -m cardiag.probe --sim         use the built-in simulator
    python -m cardiag.probe --device 2    use device number 2 from --list

It prints everything it finds and tells you where the log file is.
"""

from __future__ import annotations

import argparse
import sys

from .applog import setup_logging
from .j2534 import PYTHON_BITS, list_devices
from .obd import PIDS, PROTOCOLS, ObdClient
from .sim import SimulatedCanBus


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="CarDiag quick test")
    ap.add_argument("--list", action="store_true", help="list J2534 devices and exit")
    ap.add_argument("--sim", action="store_true", help="use the simulator")
    ap.add_argument("--device", type=int, default=None, help="device number from --list")
    ap.add_argument("--protocol", type=int, default=0,
                    help="0=auto, " + ", ".join(f"{i + 1}={p.label}" for i, p in enumerate(PROTOCOLS)))
    args = ap.parse_args(argv)

    logfile = setup_logging(console=True)
    print(f"Python: {PYTHON_BITS}-bit   Log file: {logfile}\n")

    devices = list_devices()
    print("J2534 devices installed:")
    if not devices:
        print("  (none found - is the cable's driver installed?)")
    for i, d in enumerate(devices, 1):
        ok = "OK " if d.loadable else "NO "
        print(f"  {i}. [{ok}] {d.name} | {d.vendor} | {d.dll_path}")
        print(f"          protocols: {', '.join(d.protocols) or '?'}")
        if not d.loadable:
            print(f"          problem: {d.problem}")
    print()
    if args.list:
        return 0

    if args.sim:
        bus = SimulatedCanBus()
        print("Using: simulator")
    else:
        usable = [d for d in devices if d.loadable]
        if args.device:
            if not 1 <= args.device <= len(devices):
                print("No such device number.")
                return 1
            dev = devices[args.device - 1]
        elif usable:
            dev = usable[0]
        else:
            print("No usable J2534 device. Use --sim to try the simulator.")
            return 1
        if not dev.loadable:
            print(dev.problem)
            return 1
        from .transport.j2534_bus import J2534CanBus
        print(f"Using: {dev.name}")
        bus = J2534CanBus(dev.dll_path, dev.name)
        print(f"  versions: {bus.version}")

    try:
        v = bus.battery_voltage()
        print(f"Battery voltage: {v:.2f} V" if v else "Battery voltage: not available")
        obd = ObdClient(bus)
        opt = PROTOCOLS[args.protocol - 1] if args.protocol else None
        print("Connecting to the car..." + (" (auto detect)" if opt is None else ""))
        opt = obd.connect(opt)
        print(f"  protocol: {opt.label}")
        obd.read_ecu_names()
        for e in obd.ecus:
            print(f"  module: {obd.ecu_label(e)}")
        print(f"VIN: {obd.read_vin() or '(not reported)'}")

        print("\nFault codes:")
        dtcs = obd.read_dtcs()
        for d in dtcs:
            print(f"  {d.code}  {d.kind:<9} {d.ecu_name:<28} {d.description}")
        if not dtcs:
            print("  none")

        sup = obd.read_supported_pids()
        eng = obd.engine_ecu
        wanted = [p for p in (0x01, 0x0C, 0x0D, 0x05, 0x04, 0x11, 0x06, 0x07, 0x0F, 0x10, 0x42)
                  if p in sup.get(eng, set())]
        print(f"\nLive data from {obd.ecu_label(eng)} "
              f"({len(sup.get(eng, ()))} PIDs supported):")
        for pid, val in obd.read_pids(wanted).items():
            p = PIDS[pid]
            print(f"  {p.name:<32} {val} {p.unit}")
        obd.disconnect()
        print("\nDone.")
        return 0
    except Exception as e:
        print(f"\nERROR: {e}")
        print(f"Please send the log file: {logfile}")
        return 1
    finally:
        bus.shutdown()


if __name__ == "__main__":
    sys.exit(main())
