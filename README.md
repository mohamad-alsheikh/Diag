# CarDiag – Phase 1 (OBD2 over CAN)

Multi-brand OBD2 diagnostics through a J2534 pass-thru cable.
Phase 1 reads OBD2 fault codes, shows live data, reads the VIN, and offers an
explicitly confirmed code-clear operation. It also writes a log of raw traffic.

## 1. What to install (one time)

### a) Python – the 32-bit version
The Tactrix OpenPort 2.0 driver (like most J2534 drivers) is **32-bit**, so Python
must be 32-bit too. A 64-bit Python cannot load a 32-bit driver.

Open PowerShell and run:

```powershell
winget install --id Python.Python.3.12 --architecture x86 --scope user
```

Close PowerShell and open it again. Then check:

```powershell
py -3.12-32 -c "import struct; print(struct.calcsize('P')*8, 'bit')"
```

It must print `32 bit`.

No other packages are needed. The window uses tkinter, which comes with Python.

### b) The cable driver
Install the **Tactrix OpenPort 2.0 J2534 driver** from tactrix.com ("OpenPort 2.0
drivers / ECUFlash" installer). Plug in the cable after the driver is installed.

## 2. Try it without a car (simulator)

```powershell
cd "$env:USERPROFILE\OneDrive\Desktop\diag"
```

```powershell
py -3.12-32 -m unittest discover -s tests -v
```

```powershell
py -3.12-32 run_gui.py
```

In the window, choose **Simulator (no car needed)** and click **Connect**.
Live data uses a 0.2-second minimum cycle interval by default; adjust it in the
Live data tab and watch the measured refresh rate. If a vehicle rejects a
multi-PID reply, the app falls back to single-PID requests for the session.
Before clearing codes, the app checks J2534 battery voltage when available and
asks for confirmation if it is below 12.0 V or cannot be read.

## 3. First test on a real car

1. Plug the OpenPort into the laptop (USB) and into the car's OBD port.
2. Ignition **ON** (engine can be off or running).
3. Run the command-line probe first. It prints everything it finds:

```powershell
py -3.12-32 -m cardiag.probe
```

4. Then the GUI:

```powershell
py -3.12-32 run_gui.py
```

Pick your cable in **Interface**, keep **Protocol = Auto detect**, click **Connect**.

**If something fails:** each run writes a file in the `logs` folder
(`logs\session_YYYYMMDD_HHMMSS.log`). Send that file, and say what the car is
(make, model, year).

> Note on Auto detect: it tries 500 kbit/s first (almost every car since about 2008),
> then 250 kbit/s. Listening at the wrong speed for a split second is normal for scan
> tools, but if a dashboard warning light flickers, choose the speed manually.

## 4. What each part does

```
diag/
├─ run_gui.py                 start the window
├─ cardiag/
│  ├─ j2534/                  talks to the cable's Windows DLL (any vendor)
│  │  ├─ api.py               the 10 J2534 functions via ctypes
│  │  ├─ registry.py          finds installed cables, checks 32/64-bit
│  │  └─ constants.py         numbers from the J2534 standard
│  ├─ transport/
│  │  ├─ can_bus.py           raw CAN frame interface + traffic logging
│  │  ├─ j2534_bus.py         raw CAN on a J2534 cable
│  │  └─ isotp.py             ISO 15765-2: splits/joins long messages
│  ├─ obd/
│  │  ├─ client.py            OBD2 modes 01, 03, 04, 07, 09, 0A + auto detect
│  │  ├─ pids.py              live data formulas (RPM, temps, trims, ...)
│  │  └─ dtc.py               fault code decoding + descriptions
│  ├─ data/dtc/*.json         fault code descriptions (data, not code)
│  ├─ sim/vehicle.py          pretend car for testing at the desk
│  ├─ gui/app.py              the window
│  ├─ probe.py                command-line test tool
│  └─ applog.py               session log files
├─ tests/                     automatic tests (use the simulator)
└─ logs/                      created on first run
```

How the layers fit together:
`GUI → OBD client → ISO-TP → CAN bus → J2534 DLL → cable → car`.
Phase 2 (UDS) plugs in next to the OBD client and reuses ISO-TP and CAN unchanged.
DoIP (later) will be another transport under the same UDS layer.

## 5. Design choices

* **Raw CAN + our own ISO-TP**, instead of the J2534 "ISO15765" mode. Every vendor
  supports raw CAN the same way. We can log every frame and scan any address in
  Phase 2. We are also not limited by the device's flow-control filter slots.
* **Any J2534 device.** The cable is chosen from the Windows registry, not
  hard-coded. A CarDAQ Plus 3 will appear in the list automatically once its
  driver is installed.
* **Data files.** Fault code descriptions live in `cardiag/data/dtc/`. Brand
  files and Arabic text can be added there later without changing code.
