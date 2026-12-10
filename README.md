# CarDiag – OBD2 over CAN

Multi-brand OBD2 diagnostics through a J2534 pass-thru cable. Read and diagnose
only: no programming or flashing.
It reads OBD2 fault codes, shows live data with a graph, reads the VIN, saves a
PDF session report, and offers an explained, confirmed code-clear operation.
Arabic (default) and English. It also writes a log of raw traffic.

## 1. What to install (one time)

### a) Python – the 32-bit version
Most J2534 cable drivers are **32-bit**, so Python must be 32-bit too. A 64-bit Python cannot load a 32-bit driver.

Open PowerShell and run:

```powershell
winget install --id Python.Python.3.12 --architecture x86 --scope user
```

Close PowerShell and open it again. Then check:

```powershell
py -3.12-32 -c "import struct; print(struct.calcsize('P')*8, 'bit')"
```

It must print `32 bit`.

Then install the three small packages used for the PDF report (run it from the
project folder, see step 2):

```powershell
py -3.12-32 -m pip install -r requirements.txt
```

The window itself uses tkinter, which comes with Python. The PDF uses the Arial
font already in Windows (`C:\Windows\Fonts`); no font is copied into the project.

> Two packages are pinned on purpose, because Windows Application Control
> blocked compiled files on this laptop
> ("DLL load failed … Application Control policy has blocked this file"):
> * `python-bidi` stays at 0.4.2. Newer versions include a compiled DLL.
> * `fonttools` (used by the PDF) is installed as its pure-Python version. The
>   normal Windows version has compiled files.
>
> If you installed the packages before this change, run the install command
> above again.

### b) The cable driver
You need a **J2534 (version 04.04) cable with CAN support** and its **32-bit
driver**. Install the driver from the cable maker's website, then plug in the
cable. The program finds installed cables by itself (from the Windows registry).

> No real cable has been tested yet. If your cable does not show up in
> **Interface**, check that its driver is installed and that it is a 32-bit
> J2534 driver.

### c) The NHTSA VIN database (optional)
With this file, step 2 also shows the car's **model and engine** (for example
"Camry, 2.5L 4 cyl. A25A-FKS"). It works for cars made for the US and Canada,
which is most imported cars in Oman. The VIN is looked up on this computer:
it is not sent anywhere. Without the file, CarDiag works as before and step 2
says "NHTSA database not installed".

1. Open https://vpic.nhtsa.dot.gov/downloads/ and download the newest
   **vPICList_lite_<year>_<month>.plain.zip** (about 75 MB).
2. Unzip it. You get one `.sql` file (about 340 MB).
3. In the project folder, run (change the path to where you unzipped it):

   ```powershell
   py -3.12-32 -m cardiag.vpic.convert "$env:USERPROFILE\Downloads\vPICList_lite_2026_11.sql"
   ```

   It takes under a minute and writes `%APPDATA%\CarDiag\vpic.sqlite`
   (about 140 MB). You can then delete the zip and the `.sql` file.

NHTSA updates the file every month. Run the same steps again to update. The
data is a US Government work and is in the public domain. The file is too big
for git, so it is never part of the project folder.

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

The app works in three steps: **1 Brand**, **2 Connect**, **3 Diagnose**.
Pick **Toyota** (or any brand). On step 2, choose **Simulator (no car needed)**,
click **Connect**, then **Continue**.

* **Brand screen:** all common brands in Oman and the GCC, names only. Brands
  that sell only electric cars (e.g. Tesla, BYD) are not listed. Type in
  the search box (Arabic or English) to filter them; Enter opens the first one.
  * **Toyota** has full support: step 3 has the **Modules** tab.
  * Any other brand, and the **Generic OBD2** tile, open in generic OBD2 mode:
    engine codes and live data only, with a short note that full support is coming.
  * **Auto Detect** (next to Generic OBD2) finds the brand for you. On step 2,
    press **Connect**, then **Read VIN from car**, as for any brand. The VIN
    then decides the brand (the WMI codes, then the NHTSA database). Check the car's details
    and press **Continue**. If the car does not give its VIN, type it. If
    the brand is not in our list, Continue opens generic OBD2 mode.
  * The list is in `cardiag/data/brands/index.json`. A brand becomes `"ready"`
    when it has its own brand file with module data.
* **Step 2, Connect and identify:** the chosen brand and the three steps are at
  the top.
  * Pick the cable (**Interface**) and **Protocol**, then click **Connect**. The
    page shows the connection state and the battery voltage.
  * **Connect** only connects to the car. Then click **Read VIN from car**
    (it turns blue when it is the next step): the car's details show after
    that. If the car does not give the VIN, type it by hand: 17 letters and
    numbers, never I, O or Q.
  * The page then shows the VIN and the manufacturer and model year from the
    VIN.
  * **Model and engine** come from the NHTSA database on this computer (see
    1c). "Model info from" says where they came from, or why they are missing
    (not installed, or the VIN is not in NHTSA's data, for example a car made
    for the Gulf market). NHTSA's model year is used when it differs from the
    VIN's year letter.
  * **Choose model and engine...** (next to Model) opens a small window when
    NHTSA does not know the car, for example a European or Gulf car. Pick the
    model from the make's list for that year, then the engine from that
    model's list (size, cylinders, fuel), or choose "Other" and type the
    values. The lists come from two places: our Gulf list (models and engines
    sold in the GCC, for all common Japanese, Korean, European, American and
    Chinese brands) and the NHTSA database on this computer (US and Canadian
    cars). Each engine line says which list it is from. The Gulf list is a
    first draft: its lines say "not checked" until they are confirmed on a
    real car. Every field is optional and Continue never waits for
    it. When NHTSA knows the car, the same button says **Edit model and
    engine...**. What you enter is kept until you go back to the brands (it is
    never saved to disk) and is marked "Entered by the technician" on step 2
    and in the report. Leave every field empty and click Save to remove it.
  * **Wrong brand check:** the first 3 VIN characters (the WMI) tell the maker.
    If the car is of another brand, the page says "This car is not a ... Go
    back and choose the right brand." and you cannot continue. Brands of one
    family count as the same: Toyota/Lexus, Hyundai/Kia/Genesis,
    Nissan/Infiniti, VW/Audi/Porsche/Skoda/SEAT (also Chrysler/Dodge/Jeep/RAM,
    Chery/Jetour/Exeed and Haval/GWM/Tank, which share codes). If the maker is
    not in our list, you may continue after checking the car yourself. The
    WMI lists are in `index.json`; they are not yet checked on real cars.
  * There is no way on without a VIN: if the car does not give it, type it.
  * **Continue** opens step 3. The connection stays open. Nothing is
    scanned yet: press **Fault Scan** when you are ready.
* **Step 3 layout:**
  * **Top:** the status icons (below), and on the other side the path:
    make > model and year (and the gearbox, when NHTSA knows it) > the page
    you are on (for example "Toyota > Camry 2018 (Automatic) > Auto scan").
  * **Side menu** (on the right in Arabic): **Auto scan**, **Control units**
    and **Live data**, with the **Session log** at the bottom. There is no
    service, coding or programming entry: CarDiag only reads.
  * **Footer:** "VIN: ..." with "Info: make / model / engine / year" under
    it, then the buttons **Report**, **Quick Erase**, **Fault Scan** and
    **Enter System** (only on the Auto scan page) and **Back (Esc)** (on every
    page). While a scan runs, **Stop** takes the place of **Fault Scan**. If
    the VIN and Info do not fit, they move to their own line above the
    buttons.
  * **Bottom line:** the session state, what is happening, what to do next,
    and the last action. The protocol is shown when you hover over the VCI
    icon.
* **Status icons** at the top, side by side:
  * **Battery** with the voltage: green above 12.0 V, orange from 11.5 to
    12.0 V, red below 11.5 V or when there is no reading.
  * **VCI** (the cable): filled when the J2534 interface is connected. Hover
    over it to see the cable name (for example TOPDON RLink).
  * **Internet**: whether this computer is online. CarDiag only opens a
    connection to Windows' own test address (`www.msftconnecttest.com`) and
    closes it: no data is sent, so no car or customer data leaves the
    computer. It checks once every 30 seconds, in the background.
  * **ODO**: the odometer, read from the car on Connect (OBD2 PID A6).
    Many cars do not report it: then it shows "--".
* **Back** (or **Esc**): step 3 goes back to step 2 and stays connected. If
  Quick Scan is running, it stops first and keeps the results already collected.
  Step 2 goes back to the brands and disconnects first.
* **Quick Scan:** **Fault Scan** starts it (entering step 3 does not). It reads
  the vehicle information, the OBD2 fault codes (stored, pending, permanent)
  and, for Toyota, every module in the brand file. **Fault Scan** runs it again;
  **Stop** (next to it) ends it after the current step. It only reads: it
  sends no new kinds of requests. In generic OBD2 mode it never asks the
  modules.
  * The bottom line shows the state (not connected, connecting,
    connected, identifying, scanning, complete, partial, failed), what is
    happening, and what to do next.
  * **One list of control units.** OBD2 and the module scan are not shown
    apart. A unit that answers both (for example the engine ECU on 7E0/7E8,
    or the transmission on 7E1/7E9) is one row, with its codes merged and
    each code shown once. A code that is both stored and permanent is shown
    once as each. Topology, List, Quick Erase and the report all use this
    list, so their counts always match.
  * **Auto scan** has two views of that list. **Topology** draws each
    control unit as a box under an "OBD" box: green = no codes, red = codes
    (with the count in a bubble), grey = no answer, orange = could not read,
    blue = not scanned. **List** shows one numbered line per unit: its
    full name with the short name in brackets (for example "Engine Control
    Module (ECM)"), its status ("Fault | 4", "No codes", "No answer", ...)
    and an arrow that opens it. Under a unit with codes, each code is listed:
    the code, its description and its type (stored, pending, permanent,
    history). A brand file gives the long name as `full`. The total number of
    codes and the scan progress are at the top right.
    "No answer" does not mean the car has no such system.
  * A **yellow engine symbol** next to the engine control unit (in both
    views) means its check-engine light is on. The engine unit decides this
    itself, from its own codes; we read it (OBD2 PID 01). It shows only after
    a Fault Scan, and a clear makes it go away.
  * The lines in Topology only show that each system is reached through the
    OBD connector. They are not the car's real buses (CAN, K-CAN, ...): that
    needs per-model data we have not checked yet.
  * Click a unit (a box in **Topology**, a line in **List**) to select it,
    then double-click it, press **Enter System**, or press the List's arrow. The
    unit opens on its **Trouble codes** (see **Control units** below).
    **Back (Esc)** returns to Auto scan. This does not scan again.
  * **Quick Erase** clears the codes in every system that has codes, in one
    go: the battery check, one confirmation that lists the systems (with the
    airbag warning when the airbag module is one of them), then the same
    clear requests as the single clears. Then it reads the codes again and
    shows what is left. Systems whose codes could not be read are not touched.
  * If the car stops answering, the scan stops, the cable is released, and
    the systems not reached are shown as "not scanned".
* **Settings** (the **⚙ Settings** button at the top, on every screen). A
  small window opens over the page, so you keep your place. **Save** keeps
  the choices in `%APPDATA%\CarDiag\settings.json` for next time; **Cancel**
  changes nothing.
  * **Language:** Arabic (the default) or English. All texts are in
    `cardiag/i18n/ar.json` and `en.json`.
  * **Text size:** small, normal or large. Tables and Topology boxes grow
    with the text.
  * **Units:** km or miles (and km/h or mph), °C or °F, kPa or psi. The car
    always reports km, °C and kPa; CarDiag converts them for the screen
    (the odometer, live data and its graph). The PDF report stays in km.
  * **Search Google / YouTube in** English or Arabic.
  * **Live data:** the seconds between reads (0.2 to 5).
  * **Save reports in:** the folder the report's Save window starts in.
  * Safety steps are not settings: the battery check and the confirmation
    before a clear, and the question about the VIN in the PDF, always stay.
  * Settings can't be changed while a clear or a report is running.
* **Fault codes:** if a code has no description in the database, the window says so.
  About 9,500 generic codes have a description in English and in Arabic. The
  Arabic titles use one fixed word for each term (see `glossary_ar.json`). For a
  code with only English text, the Arabic window shows the English text with a
  note.
* **Control units:** every control unit of the scan as a tile, like the brand
  tiles on the first screen. It is the same list as Auto scan, so the engine is
  one tile. Each tile shows the unit's name, its status colour (the Topology
  colours) and the number of codes. The tiles fill the window width; in
  Arabic they start on the right. Click a tile to open the unit. A unit opened
  from Auto scan opens the same way:
  * The unit's own menu takes the place of the main menu (on the left in
    English, on the right in Arabic). The header path shows where you are,
    for example "Toyota > Camry 2018 > Auto scan > ABS / VSC > Trouble codes".
  * The footer has **Erase codes**, **Read codes**, **Search Google**,
    **Search YouTube** and **Back (Esc)**. Back returns to the tiles, or to
    Auto scan if the unit was opened there, and the main menu comes back.
  * The menu has three parts. Opening them sends nothing to the car:
    * **ECU information:** what the scan read: name, address, protocol
      (UDS, KWP on CAN, OBD2), the reply address and ECU name from OBD2
      (Mode 09), the module's identification, and whether its data is
      checked on a real car.
    * **Trouble codes:** a table with each code, its status (stored, pending,
      permanent, history) and its description. A code that is both stored
      and permanent has a line for each.
      * **Erase codes** clears this unit's codes. It uses the same battery
        check and confirmation as the other clears, with the airbag warning
        for the airbag module. For a unit with OBD2 codes the dialog says
        that the OBD2 clear reaches all engine and emission units at once.
      * **Read codes** asks this unit for its codes again and shows what it
        says now (for example after a repair). It only reads: the same
        requests as the scan, for this unit only. Nothing is cleared.
    * **Live data:** for a unit that answers OBD2 (the engine, and the
      transmission if it answers), the OBD2 live data of that unit. Other
      modules say "Live data for this unit is not available yet": we have no
      checked data for them.
* **Search a code online:** on a unit's **Trouble codes**, click a code, then
  **Search Google** or **Search YouTube**. Your web browser opens with
  the code and the car's make, model, year and engine size, for example
  `P0171 Toyota Camry 2018 2.5L`. The make and year come from the VIN (the
  WMI list in `index.json`); the model and engine size come from the NHTSA
  database, when it knows the car, or from what you entered on step 2. Otherwise the brand you picked gives the
  make. If the make is
  unknown, the search uses the code and its English title. To search in
  Arabic, pick it in **Settings**. The VIN itself is never sent.
* **Live data** (the menu item opens the engine's page on Live data): pick
  values on the side list, click **Start**. The table shows value, unit, min
  and max. Choose one or two values under the table to draw them on the graph
  (last 60 seconds). The cycle interval is 0.2 s minimum by default; if a
  vehicle rejects a multi-PID reply, the app falls back to single-PID requests.
* **Report** (footer button) works after a Fault Scan. It writes a
  PDF diagnostic report, titled with the brand you
  picked (for example "Toyota Vehicle Diagnostic Report"). In order it shows:
  vehicle information (make, year, model, engine, VIN, odometer, license
  plate; model and engine from the NHTSA database or entered by the
  technician, with a "Model info from" line that says which), customer
  information, device information (app, J2534 cable, report ID, repair order
  number), "Systems scanned" (the same control-unit list as Auto scan), the fault
  codes grouped by system with their status (Active, Stored, Pending, Permanent,
  History), then technician notes, signature lines and a short disclaimer.
  Every page has a line with the vehicle, the test time and the report ID, and
  "Page n of N".
  * First a small **Report details** window opens. Plate, customer name and
    phone, technician, repair order number and notes are all optional; an empty
    field shows as "-". They are kept until you go back to the brand screen.
  * **Odometer:** if the car reports it (OBD2 PID A6, read only), the field is
    filled and locked, and the report says "read from vehicle". Many cars do not
    report it; then you can type it from the dashboard, and the report says
    "entered by technician".
  * "Active" means the module said the fault is present right now (UDS modules
    only). OBD2 codes have no such flag, so they show Stored / Pending / Permanent.
  * It asks whether to include the VIN, since reports may be shared.
* **Clearing codes** (Quick Erase, or a unit's **Erase codes**) first checks
  the battery (warns below 12.0 V or if unknown), then explains what will be
  erased (codes, freeze frame data, readiness monitors) and that permanent
  codes stay until the car confirms the repair.
* **Modules** (Toyota / Lexus for now): Fault Scan asks every module in the
  brand file (engine, transmission, ABS, airbag, body, cluster) whether it is
  there, finds out whether it speaks UDS or "KWP2000 on CAN", and reads its
  fault codes (stored, pending, history) and identification. A module that does
  not answer is shown in grey: not every car has every module. Addresses that
  have not been confirmed on a real car say so under **ECU information**.
  Module codes are also in the PDF report.

## 3. First test on a real car

1. Plug the J2534 cable into the laptop (USB) and into the car's OBD port.
2. Ignition **ON** (engine can be off or running).
3. Run the command-line probe first. It prints everything it finds:

```powershell
py -3.12-32 -m cardiag.probe
```

4. Then the GUI:

```powershell
py -3.12-32 run_gui.py
```

Pick the brand. On step 2, pick your cable in **Interface**, keep
**Protocol = Auto detect**, click **Connect**. Check that the VIN, maker and
year are right, then click **Continue**.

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
│  ├─ diag/                   module scan (UDS and KWP2000 on CAN), read-only
│  │  ├─ services.py          the ONLY services allowed to be sent (whitelist)
│  │  ├─ brands.py            loads and checks the brand files
│  │  ├─ client.py            one module: detect protocol, codes, identification
│  │  └─ scan.py              scan all modules of a brand, clear one module
│  ├─ data/dtc/<lang>/*.json  fault code descriptions, English and Arabic
│  │                          (en/obdex_generic.json: generic codes from OBDex,
│  │                          ar/obdex_generic.json: their Arabic translation)
│  ├─ data/dtc/glossary_ar.json  fixed Arabic word for each English term
│  ├─ data/vehicles/gulf.json  Gulf models and engines (draft), each line
│  │                          with its source and verified true/false
│  ├─ data/brands/*.json      module addresses, names (ar/en), data identifiers,
│  │                          each with its source and verified true/false
│  │                          (index.json: the brand list on the first screen,
│  │                          with WMI codes and brand families)
│  ├─ brand_index.py          brand list, search filter and tile layout
│  ├─ quickscan.py            Quick Scan: session states, the scan, the one
│  │                          list of control units (OBD2 and modules merged),
│  │                          scan progress
│  ├─ topology.py             where each system box goes in the Topology view
│  ├─ erase.py                Quick Erase: which systems, the clears, re-read
│  ├─ netcheck.py             internet icon: a connection test, nothing sent
│  ├─ vin.py                  typed VIN check, make and year from the VIN,
│  │                          wrong-brand check
│  ├─ vpic/                   offline VIN decoding with NHTSA's vPIC data:
│  │                          convert.py (NHTSA's .sql file -> vpic.sqlite),
│  │                          decoder.py (NHTSA's own decoding steps, in Python),
│  │                          catalog.py (model and engine lists for step 2)
│  ├─ vehicle_lists.py        Gulf list + NHTSA lists for the model and engine window
│  ├─ vehicle_ident.py        model, engine and their source for the VIN in use
│  │                          (NHTSA or typed by the technician)
│  ├─ connect_flow.py         step 2: what it shows, when Continue is allowed
│  ├─ i18n/                   ar.json, en.json + right-to-left text helpers
│  ├─ presentation.py         code grouping, value formatting (no window needed)
│  ├─ report/                 session report: model.py (content), pdf.py (drawing),
│  │                          details.py (plate, customer, odometer typed by hand)
│  ├─ settings.py             remembered choices (language, text size, units,
│  │                          search language, live interval, report folder)
│  ├─ websearch.py            search text and Google / YouTube link for a code
│  ├─ sim/vehicle.py          pretend car for testing at the desk
│  ├─ gui/                    the window: app.py, home.py (brand screen),
│  │                          connect_page.py (step 2), side_menu.py,
│  │                          autoscan_page.py, topology_view.py and
│  │                          unit_list.py (step 3 Auto scan), units_page.py (Control units: tiles
│  │                          and one unit's page), status_icons.py (battery, VCI,
│  │                          internet icons and the odometer), mil_icon.py (yellow check-engine
│  │                          symbol), report_form.py (report details
│  │                          window), vehicle_form.py (model and engine
│  │                          window), settings_dialog.py (Settings window),
│  │                          widgets.py, dialogs.py
│  ├─ probe.py                command-line test tool
│  └─ applog.py               session log files
├─ tests/                     automatic tests (use the simulator)
└─ logs/                      created on first run
```

How the layers fit together:
`GUI → OBD client → ISO-TP → CAN bus → J2534 DLL → cable → car`.
The module scan (`diag/`) sits next to the OBD client and reuses ISO-TP and CAN.
ISO-TP also supports "extended addressing" (one address byte in front of every
frame, used by Toyota body modules on 750/758). CAN FD is not implemented yet;
`Addressing.frame_len` is where it will plug in. DoIP (later) will be another
transport under the same layer.

## 5. Design choices

* **Raw CAN + our own ISO-TP**, instead of the J2534 "ISO15765" mode. Every vendor
  supports raw CAN the same way. We can log every frame and scan any address in
  Phase 2. We are also not limited by the device's flow-control filter slots.
* **Any J2534 device.** The cable is chosen from the Windows registry, not
  hard-coded. A CarDAQ Plus 3 will appear in the list automatically once its
  driver is installed.
* **Data files.** Fault code descriptions live in `cardiag/data/dtc/<lang>/`.
  Our own texts (English and Arabic) are in `generic_sae.json`. The other
  generic codes come from [OBDex](https://github.com/foerbsnavi/OBDex)
  (`en/obdex_generic.json`), which is free to use (CC0 public domain). Its file
  records the source and version. Codes we already had keep our wording.
  `ar/obdex_generic.json` is our Arabic translation of the OBDex titles. All
  Arabic titles use the fixed terms in `data/dtc/glossary_ar.json`, and a test
  checks this.
  Brand module data lives in `cardiag/data/brands/<brand>.json`. Every module and
  data identifier must give its `source` and `verified` (true/false), or the
  file is refused. Unverified entries are labelled as such in the window and PDF.
  The Gulf model and engine list (`cardiag/data/vehicles/gulf.json`) follows
  the same rule: every engine line has `source` and `verified`, and a test
  checks that no line is verified yet.
* **Read-only, enforced in one place.** Every request to a module passes
  `diag/services.py`. Allowed: session control (default / extended only),
  tester present, read codes, read data / identification, and clear codes
  (only after the user's confirmation). Everything that writes, programs,
  resets, unlocks or controls the car (0x27, 0x2E, 0x31, 0x34, 0x36, 0x11, …)
  is refused before anything is sent.
* **VIN decoding on this computer.** NHTSA publishes its whole VIN database
  (vPIC) for download. `cardiag/vpic/convert.py` turns it into one SQLite
  file, and `decoder.py` follows NHTSA's own decoding code step by step, so
  the answers are NHTSA's answers. A test compares it with answers recorded
  once from NHTSA's website for made-up VINs. The VIN is not sent anywhere.
* **Right-to-left on Windows.** Tk draws text left-to-right unless told otherwise,
  so each Arabic line is wrapped in invisible direction marks, and long texts
  are line-broken by the program (Tk's own wrapping loses the marks). Layouts,
  table columns and tabs are mirrored in Arabic. Logic that can be tested
  without a window (translations, grouping, formatting, report content) is kept
  outside `gui/`.
