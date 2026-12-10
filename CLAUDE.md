# CarDiag – instructions for coding agents

CarDiag is a Windows desktop tool for reading car diagnostics through a J2534
pass-thru cable. It is designed for any J2534 04.04 cable with CAN support and
a 32-bit driver. No real cable has been tested yet: the cable is not bought,
and the likely target is a TOPDON RLink. Nothing in the code may be specific to
one vendor. It reads OBD2 codes, live data, VIN and module codes (UDS / KWP2000 on
CAN), and writes a PDF report. The UI is Arabic (default) and English, written
in tkinter. The README has the user-facing details and the layer diagram. This
file covers what an agent needs to work safely and avoid surprises.

## Scope

- Cars from about 2010 onward, **CAN only**.
- Don't add K-Line, KWP2000 over K-Line or J1850.
- DoIP and CAN FD come later (see the roadmap).
- The first brand is Toyota, for the Oman market.

## Roadmap

1. Stability – done.
2. Real-car test – waiting for the cable.
3. Usability – done.
4. UDS module scan – done.
5. Trusted repair-info database.
6. AI-guided troubleshooting.
7. DoIP and CAN FD.

Later, as their own phases:

- **Active tests** (0x2F, and selected 0x31 routines). They need a per-module
  allow-list, an engine-off check, a time limit, a stop button, and a return to
  default when the cable disconnects. Until that phase starts, the safety rules
  below keep these services blocked.
- **Programming, coding and security access** come last, if ever.

Never start a phase unless the user asks for it.

## Commands

Always use the **32-bit** interpreter. The J2534 driver DLL is 32-bit, and
`python` / `py` alone may start a 64-bit Python that cannot load it.

```powershell
py -3.12-32 -m unittest discover -s tests            # full suite, ~185 tests, ~20 s
py -3.12-32 -m unittest tests.test_diag -v           # one file
py -3.12-32 -m unittest tests.test_diag.ServiceWhitelistTests   # one class
py -3.12-32 -m pip install -r requirements.txt       # PDF dependencies
py -3.12-32 run_gui.py                               # GUI; pick "Simulator" to run without a car
```

- **If `py -3.12-32` says "No installed Python found!"** (this happens in a
  sandboxed agent shell, such as Codex's Windows sandbox), call the same 32-bit
  interpreter by its full path. Python is installed for the user only and is
  registered only in that user's part of the registry (HKCU). A sandbox that
  runs commands under another account can't read it, but it can still run the
  file. In PowerShell:

  ```powershell
  $py = "C:\Users\Autom\AppData\Local\Programs\Python\Python312-32\python.exe"
  & $py -c "import struct; print(struct.calcsize('P')*8, 'bit')"   # must print 32 bit
  & $py -m unittest discover -s tests
  ```

  Don't fall back to `python` or the `WindowsApps\python.exe` alias: those are
  not this 32-bit interpreter. Don't reinstall or re-register Python to fix
  this; the 32/64-bit setup stays as it is until the cable is tested.
- Tests use plain `unittest` and the simulator (`cardiag/sim/vehicle.py`). There
  is no pytest, linter or formatter configured; don't add one without asking.
- `py -3.12-32 -m cardiag.probe` talks to a **real car** through the cable. Do not
  run it, or the GUI against real hardware, unless the user asks you to.
- You cannot test on a real car. Say so when a change depends on real-vehicle
  behaviour, and say what the user should check on the car.

## Safety rules (non-negotiable)

This tool is connected to real cars. A wrong request can unlock, reset or
reprogram a module.

1. **Read-only.** There are two request paths, guarded differently:
   - **Module requests (UDS / KWP2000 on CAN)** in `cardiag/diag/` all pass
     `cardiag/diag/services.py` → `check()`. Never send a module request that
     bypasses it, and never add a service or sub-function to `ALLOWED` without
     the user explicitly asking for that service. Write, program, reset, unlock,
     routine and I/O control services (0x11, 0x27, 0x2E, 0x2F, 0x31, 0x34, 0x36,
     0x3D, 0x85, …) stay blocked. Programming session (UDS 10 02) stays blocked.
   - **OBD2 requests (SAE J1979)** in `cardiag/obd/client.py` do **not** go
     through `check()`. The client sends only fixed, read-only modes (01, 03, 07,
     09, 0A) plus Mode 04 (clear) in `clear_dtcs()`. Don't add other modes or
     free-form requests there.
2. **Clearing codes always needs confirmation.** All clear paths start in
   `gui/app.py` `clear_codes()`: first the battery check (warn below 12.0 V or
   when the voltage is unknown), then a confirmation dialog.
   - OBD2 clear: `ObdClient.clear_dtcs()` (Mode 04) is called only after that
     dialog. It has no `check()` guard of its own, so never call it from
     anywhere else. The other callers are Quick Erase and the unit clear (below),
     through `run_quick_erase()`.
   - Module clear: `allow_clear=True` is passed to `check()` only after the
     user confirms the module dialog (`module_clear_body`). Keep the extra
     airbag/SRS warning and explanations.
   - Quick Erase (step 3): `cardiag/erase.py` `run_quick_erase()` clears every
     system that has codes, using only the two clears above. `gui/app.py`
     `quick_erase()` calls it through `clear_codes()`, after one confirmation
     (`quick_erase_body`, with the airbag warning when the airbag module is
     included) and only with `confirmed=True`; it refuses otherwise.
   - Unit clear: an open unit's "Erase codes" footer button
     (`gui/app.py` `clear_unit_codes()`) builds Quick Erase's plan for that one
     unit and runs `run_quick_erase()` through `clear_codes()`, after one
     confirmation (`unit_clear_body`, with the airbag warning and, when OBD2
     codes are part of it, the note that Mode 04 reaches every emission unit).
   Any new clear path needs the same battery check, dialog and explanations.
   None of these checks may become an option in Settings
   (`gui/settings_dialog.py`), and neither may the PDF's VIN question.
3. **`verified` means "confirmed on a real car with this program".** In
   `cardiag/data/brands/*.json` every module and data identifier needs `source`
   and `verified`. New entries are `"verified": false`. Only set `true` when the
   user says they confirmed it on a car, and give the `source`. A test asserts
   that no Toyota entry is verified. The same holds for every engine line in
   `cardiag/data/vehicles/gulf.json` (the Gulf model and engine list, a draft
   with `"source": "draft"`); `tests/test_gulf_list.py` checks it.
4. **Privacy.** `logs/` holds raw traffic, VINs and customer car data: never
   commit it, and don't paste VINs into commits, PRs or issues. The PDF asks
   before including the VIN; keep that. The VIN is decoded on this computer
   (`cardiag/vpic`) and never leaves it. The planned online NHTSA lookup may
   send the VIN to NHTSA only, and only when the user turns that setting on.
   No other service ever gets the VIN, and web searches never contain it.
5. **No licensed files.** Never commit vendor DLLs, drivers, firmware or OEM data
   files (ODX/PDX/CBF/…). `.gitignore` already blocks them; don't weaken it.
   NHTSA's vPIC data is public domain but too big for git (GitHub refuses files
   over 100 MB): the converted `vpic.sqlite` lives in `%APPDATA%\CarDiag`, and
   `.gitignore` blocks `*.sqlite` and the `vPICList*` downloads.

## Architecture in one breath

Paths in this section are relative to `cardiag/`.

`gui/` → `obd/client.py` (OBD2) or `diag/` (module scan) → `transport/isotp.py`
(our own ISO-TP) → `transport/can_bus.py` → `transport/j2534_bus.py` →
`j2534/api.py` (ctypes) → cable.

- We use **raw CAN + our own ISO-TP**, not the J2534 ISO15765 mode. This is on
  purpose (vendor-neutral, full frame logging, any address). Don't "simplify" it
  to the driver's ISO15765 mode.
- The simulator (`sim/vehicle.py`) is a `CanBus` too, so the whole stack above
  the cable runs in tests. When you add a protocol feature, teach the simulator to
  answer it and test end to end through it.
- Cables are found from the Windows registry (`j2534/registry.py`), never
  hard-coded.
- CAN FD is not implemented: `Addressing.frame_len` is where it will plug in.
- VIN decoding (model, engine) is offline: `vpic/convert.py` turns NHTSA's
  PostgreSQL dump into `vpic.sqlite`, and `vpic/decoder.py` is a step-by-step
  port of NHTSA's `spvindecode` (places where we follow what the SQL means
  rather than a bug in it are marked `PG:`). `vehicle_ident.py` turns the result
  into what the app shows, with its source. Keep the decoder in step with
  NHTSA's code; `tests/test_vpic.py` compares it with recorded NHTSA answers
  when the real file is installed, and with a made-up dump otherwise.
- When NHTSA does not know the car, the technician picks or types the model and
  engine on step 2 (`gui/vehicle_form.py`; lists from `vehicle_lists.py`,
  which merges our Gulf list `data/vehicles/gulf.json` with NHTSA's
  `vpic/catalog.py`; checks in `vehicle_ident.tech_ident`). The Gulf list
  covers all common brands, not one brand. That entry has `source="tech"`, is
  shown as "Entered by the technician", and lives in `App.tech_ident` for the
  session only: never write it (or the VIN) to disk.

## GUI and threading

- `gui/app.py` runs all car traffic on one background `Worker` thread. Worker code
  must not touch Tk objects. It passes plain values back, and the window thread
  picks them up in `_poll_ui` (via `root.after`). Keep that split.
- Keep logic out of `gui/`. Text building, grouping, formatting and report
  content go in `presentation.py`, `report/model.py`, `gui/validation.py` and so
  on, so they can be unit-tested without a window. Dialog bodies
  (e.g. `module_clear_body`) are built in `presentation.py`.

## Translations (Arabic and English)

- Every user-visible string goes in **both** `cardiag/i18n/en.json` and
  `cardiag/i18n/ar.json`, with the same keys and the same `{placeholders}`.
  Arabic is the default, and missing Arabic falls back to English. Don't rely on
  that fallback: add the Arabic text.
- No literal UI text in `gui/`. `tests/test_i18n.py` parses the GUI code and fails
  on hardcoded strings in `Label`, `Button`, message boxes, `_set_status`, etc. It
  also checks that every key used in code exists. Keys must start with one of the
  prefixes listed in `PREFIXES` there; add a prefix there if you introduce a new
  group.
- Right-to-left: Arabic lines are wrapped in direction marks and line-broken by
  our code (`i18n.wrap_text`, `rtl_marks`), because Tk's own wrapping loses the
  marks. Use those helpers instead of Tk `wraplength` for Arabic text. Layouts,
  table columns and tabs are mirrored in Arabic.
- Fault-code descriptions live in `cardiag/data/dtc/<lang>/*.json`. Brand module
  names in the brand files have `en` and `ar`. `en/obdex_generic.json` is
  imported from OBDex (CC0) and records its `_source` and `_license`; don't edit
  it by hand. Our own English wording goes in `en/generic_sae.json`, and a code
  there is left out of the OBDex file (a test checks that they don't overlap).
  Any new imported DTC file must record `_source` and `_license`.
- Every English code needs an Arabic title in `ar/` (`ar/generic_sae.json` for our
  codes, `ar/obdex_generic.json` for the OBDex ones). Arabic titles use the fixed
  terms in `cardiag/data/dtc/glossary_ar.json` (one Arabic word per English term,
  abbreviations such as EVAP and ECM kept in Latin letters). A test checks every
  title against it. Don't change a glossary term without the user's approval; if
  a new title needs a longer phrase, add a compound term and tell the user.
- User-facing errors are translated and must not show raw exception text
  (see `LocalizedErrorTests`).

## Dependencies and platform

- Windows only, 32-bit Python 3.12. tkinter is from the standard library.
- Only three packages, all pinned, all for the PDF (`requirements.txt`), plus
  fpdf2's `fonttools`, pinned to its pure-Python wheel.
  **`python-bidi` stays at 0.4.2:** newer versions ship a compiled DLL that
  Windows Application Control blocks on the target laptop. The normal Windows
  `fonttools` wheel has compiled `.pyd` files that were blocked too.
  `tests/test_dependencies.py` checks both. Prefer the standard
  library over new dependencies, and ask before adding one. Any new package must
  be pure Python or proven to load on that machine.
- The PDF uses Arial from `C:\Windows\Fonts`. Don't bundle fonts.

## Workflow and conventions

- Work on a feature branch (`phase<N>-<topic>` or `fix-<topic>`) and open a PR
  into `main`. Don't commit to `main` directly.
- Run the full test suite before every commit. Add tests with each change; new
  behaviour that talks to a module gets a simulator test.
- Commit messages: imperative subject under ~72 characters, then a body of short
  `-` bullets saying what changed and why, file by file where useful. Mention
  "Arabic and English" when texts change, and end with the new test count
  (e.g. "130 tests in total").
- Write user-facing text and docs in plain, simple language with short sentences,
  in the README's style. Arabic is the main UI language; English texts stay
  simple so they translate cleanly.
- Update the README when you change what the user sees or how to install or run
  the tool, and update its section 4 tree when you add a module.
