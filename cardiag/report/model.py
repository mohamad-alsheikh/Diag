"""What goes into the diagnostic report, already translated and formatted.

The order follows a common workshop report: title, vehicle, customer and
device information, the systems scanned, the fault codes (DTCs) per system,
then technician notes, signature lines and a disclaimer. Every page also
carries a running line (vehicle, test time, report ID) and its page number.

"Systems scanned" and the DTC list are both built from the same ScanSummary
that the Vehicle tab shows, so their totals always match the window.

build_report() returns plain data; pdf.py only draws it. Both work without
tkinter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .. import __version__
from ..diag import MODULE_KINDS
from ..i18n import Translator
from ..presentation import KIND_ORDER, dtc_description
from ..quickscan import SYS_FAULTS, SYS_OK, ScanSummary
from ..vin import make_for_vin, year_from_vin
from .details import ODO_TECHNICIAN, ODO_VEHICLE, ReportDetails, format_km, odometer_for_report

APP_NAME = "CarDiag"
DASH = "-"
STATUS_ORDER = ("Stored", "Pending", "Permanent", "History")


@dataclass
class SessionSnapshot:
    """Everything known about the session at the moment the report is made."""
    brand_name: str | None = None          # brand chosen in step 1; None = Generic OBD2
    vin: str | None = None                 # read from the car, or typed on step 2
    odometer: float | None = None          # read from the car (PID A6), km
    details: ReportDetails = field(default_factory=ReportDetails)
    interface: str | None = None           # J2534 cable name (or the simulator)
    protocol: str | None = None
    summary: ScanSummary = field(default_factory=ScanSummary)
    dtcs: list | None = None               # OBD2 codes, None = not read
    modules: list | None = None            # ModuleResult list, None = not scanned
    test_time: datetime | None = None      # when the scan ended


@dataclass
class InfoBlock:
    title: str
    pairs: list[tuple[str, str]]


@dataclass
class SystemLine:
    kind: str                  # "section" (a heading row) or "system"
    name: str
    address: str = ""
    result: str = ""           # quickscan SYS_* for a system
    count: int | None = None
    text: str = ""             # what the status column says


@dataclass
class DtcLine:
    code: str
    description: str
    status: str
    known: bool = True         # description found in the database


@dataclass
class DtcGroup:
    title: str                 # "<system> (n DTCs)"
    system: str
    count_text: str            # "n DTCs": drawn apart from the name, so Arabic
    rows: list[DtcLine]        # lines keep the number in its place


@dataclass
class ReportData:
    lang: str
    rtl: bool
    title: str
    app_name: str
    report_id: str
    running: tuple[str, str, str]           # vehicle, test time, report ID
    page_label: str                         # has {page} and {total}
    blocks: list[InfoBlock]
    systems_title: str
    systems_headers: tuple[str, str, str]   # system, address, status
    systems: list[SystemLine]
    systems_note: str | None
    dtc_title: str
    dtc_headers: tuple[str, str, str]       # code, description, status
    dtc_groups: list[DtcGroup]
    dtc_note: str | None
    notes_title: str
    notes: str
    sign_lines: list[tuple[str, str]]
    keep_note: str
    disclaimer: str
    vin_included: bool
    system_count: int
    code_count: int


def report_id(now: datetime) -> str:
    return now.strftime("CD-%Y%m%d-%H%M%S")


def dtc_status(kind: str, active: bool, tr: Translator) -> str:
    key = f"report.status_active.{kind}" if active and tr.has(
        f"report.status_active.{kind}") else f"report.status.{kind}"
    return tr(key)


def _lines(dtcs, kinds, tr: Translator) -> list[DtcLine]:
    """One row per code and type, as the window counts them (see code_count)."""
    active: dict[tuple, bool] = {}
    for d in dtcs:
        if d.kind in kinds:
            key = (d.code, d.kind, d.ecu_id)
            active[key] = active.get(key, False) or getattr(d, "active", False)
    keys = sorted(active, key=lambda k: (STATUS_ORDER.index(k[1]) if k[1] in STATUS_ORDER
                                         else 9, k[0]))
    out = []
    for key in keys:
        code, kind, _ = key
        text, status = dtc_description(code, tr)
        out.append(DtcLine(code, text, dtc_status(kind, active[key], tr), status == "known"))
    return out


def _status_text(row, tr: Translator) -> str:
    if row.result in (SYS_OK, SYS_FAULTS):
        return str(row.count or 0)
    return tr(f"summary.result.{row.result}")


def build_report(snap: SessionSnapshot, tr: Translator, include_vin: bool,
                 now: datetime | None = None) -> ReportData:
    now = now or datetime.now()
    test_time = snap.test_time or now
    rid = report_id(now)
    d = snap.details

    # ---------------------------------------------------------- vehicle
    make_entry = make_for_vin(snap.vin)
    make = (make_entry.name(tr.lang) if make_entry and not make_entry.shared
            else snap.brand_name or DASH)
    year = year_from_vin(snap.vin)
    if not snap.vin:
        vin_text = tr("report.vin_unknown")
    elif include_vin:
        vin_text = snap.vin
    else:
        vin_text = tr("report.vin_withheld")
    km, source = odometer_for_report(snap.odometer, d)
    if source == ODO_VEHICLE:
        odo_text = tr("report.odo_vehicle", km=format_km(km))
    elif source == ODO_TECHNICIAN:
        odo_text = tr("report.odo_technician", km=format_km(km))
    else:
        odo_text = DASH
    vehicle = InfoBlock(tr("report.vehicle_info"), [
        (tr("report.make"), make), (tr("report.year"), str(year) if year else DASH),
        (tr("report.vin"), vin_text), (tr("report.odometer"), odo_text),
        (tr("report.plate"), d.plate or DASH)])
    customer = InfoBlock(tr("report.customer_info"), [
        (tr("report.customer_name"), d.customer_name or DASH),
        (tr("report.customer_phone"), d.customer_phone or DASH)])
    device = InfoBlock(tr("report.device_info"), [
        (tr("report.app"), f"{APP_NAME} {__version__}"),
        (tr("report.cable"), snap.interface or DASH),
        (tr("report.protocol"), snap.protocol or DASH),
        (tr("report.technician"), d.technician or DASH),
        (tr("report.report_id"), rid),
        (tr("report.repair_order"), d.repair_order or DASH)])

    # ---------------------------------------------------------- systems + DTCs
    summary = snap.summary
    modules = {r.module.uid: r for r in (snap.modules or [])}
    systems: list[SystemLine] = []
    groups: list[DtcGroup] = []
    for section in ("obd", "modules"):
        rows = summary.section(section)
        if not rows:
            continue
        if section == "obd":
            heading = tr("summary.section_obd", codes=summary.total("obd"))
        else:
            heading = tr("summary.section_modules", brand=snap.brand_name or DASH,
                         codes=summary.total("modules"))
        systems.append(SystemLine("section", heading))
        for row in rows:
            systems.append(SystemLine("system", row.name, row.address, row.result, row.count,
                                      _status_text(row, tr)))
            if row.result != SYS_FAULTS:
                continue
            if section == "obd":
                lines = _lines([x for x in snap.dtcs or () if x.ecu_id == row.target],
                               KIND_ORDER, tr)
            else:
                r = modules.get(row.target)
                lines = _lines(r.dtcs if r else (), MODULE_KINDS, tr)
            one = "_one" if len(lines) == 1 else ""
            groups.append(DtcGroup(tr(f"report.dtc_group{one}", system=row.name,
                                      count=len(lines)),
                                   row.name, tr(f"report.dtc_count{one}", count=len(lines)),
                                   lines))
    code_count = sum(len(g.rows) for g in groups)
    system_count = sum(1 for s in systems if s.kind == "system")
    if code_count:
        dtc_note = None
    elif snap.dtcs is None and snap.modules is None:
        dtc_note = tr("report.codes_not_read")
    else:
        dtc_note = tr("report.no_codes")

    vehicle_text = " ".join(x for x in (make if make != DASH else "",
                                        str(year) if year else "") if x) or DASH
    time_text = test_time.strftime("%Y-%m-%d %H:%M")
    return ReportData(
        lang=tr.lang, rtl=tr.rtl,
        title=(tr("report.title_brand", brand=snap.brand_name) if snap.brand_name
               else tr("report.title_generic")),
        app_name=f"{APP_NAME} {__version__}",
        report_id=rid,
        running=(vehicle_text, tr("report.running_time", time=time_text),
                 tr("report.running_id", id=rid)),
        page_label=tr("report.page_of", page="{page}", total="{total}"),
        blocks=[vehicle, customer, device],
        systems_title=tr("report.systems_title", count=system_count),
        systems_headers=(tr("report.col_system"), tr("report.col_address"),
                         tr("report.col_result")),
        systems=systems,
        systems_note=None if systems else tr("report.systems_none"),
        dtc_title=tr("report.dtc_title", count=code_count),
        dtc_headers=(tr("report.col_dtc"), tr("report.col_desc"), tr("report.col_status")),
        dtc_groups=groups,
        dtc_note=dtc_note,
        notes_title=tr("report.notes_title"),
        notes=d.notes,
        sign_lines=[(tr("report.sign_customer"), d.customer_name),
                    (tr("report.sign_technician"), d.technician),
                    (tr("report.sign_date"), "")],
        keep_note=tr("report.keep_note"),
        disclaimer=tr("report.disclaimer"),
        vin_included=bool(include_vin and snap.vin),
        system_count=system_count,
        code_count=code_count,
    )


def default_filename(now: datetime | None = None) -> str:
    now = now or datetime.now()
    return now.strftime("CarDiag_report_%Y%m%d_%H%M.pdf")
