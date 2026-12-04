"""What goes into a session report, already translated and formatted.

build_report() takes a snapshot of the session and returns plain data; the
PDF writer (pdf.py) only draws it. Both work without tkinter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .. import __version__
from ..i18n import Translator
from ..obd.pids import PIDS
from ..presentation import (KindGroup, battery_no_power, battery_text, format_value,
                            group_dtcs, mil_text, pid_name, unit_name)


@dataclass
class SessionSnapshot:
    """Everything known about the car at the moment the report is made."""
    vin: str | None = None
    battery: float | None = None
    protocol: str | None = None
    interface: str | None = None
    mil: object = None                      # MonitorStatus or None
    module_labels: dict[int, str] = field(default_factory=dict)
    dtcs: list | None = None                # None = codes were not read
    live: dict[int, object] | None = None   # pid -> decoded value
    live_time: datetime | None = None


@dataclass
class ReportData:
    lang: str
    rtl: bool
    title: str
    date_label: str
    date_text: str
    vehicle_title: str
    fields: list[tuple[str, str]]
    modules_title: str
    modules: list[str]
    codes_title: str
    codes_note: str | None
    code_groups: list[KindGroup]
    code_headers: tuple[str, str, str]      # code, module, description
    live_title: str
    live_note: str | None
    live_rows: list[tuple[str, str, str]]   # parameter, value, unit
    live_headers: tuple[str, str, str]
    footer: str
    page_label: str                         # contains {page}
    vin_included: bool
    battery_warning: str | None = None      # shown in red under the vehicle fields

def build_report(snapshot: SessionSnapshot, tr: Translator, include_vin: bool,
                 now: datetime | None = None) -> ReportData:
    now = now or datetime.now()

    if not include_vin:
        vin_text = tr("report.vin_withheld")
    else:
        vin_text = snapshot.vin or tr("report.vin_unknown")
    unknown = tr("report.unknown")
    fields = [
        (tr("report.vin"), vin_text),
        (tr("report.battery"), battery_text(snapshot.battery, tr)
         if snapshot.battery is not None else unknown),
        (tr("report.mil"), mil_text(snapshot.mil, tr) if snapshot.mil is not None else unknown),
        (tr("report.protocol"), snapshot.protocol or unknown),
        (tr("report.interface"), snapshot.interface or unknown),
    ]

    labels = snapshot.module_labels

    def label_for(ecu_id):
        return labels.get(ecu_id, f"{tr('ecu.generic')} [{ecu_id:X}]")

    if snapshot.dtcs is None:
        groups, codes_note = [], tr("report.codes_not_read")
    else:
        groups = [g for g in group_dtcs(snapshot.dtcs, tr, label_for) if g.count]
        codes_note = None if groups else tr("report.no_codes")

    live_rows = []
    for pid, value in (snapshot.live or {}).items():
        unit = PIDS[pid].unit if pid in PIDS else ""
        live_rows.append((pid_name(pid, tr), format_value(value), unit_name(unit, tr)))
    if live_rows:
        when = snapshot.live_time or now
        live_note = tr("report.live_time", time=when.strftime("%H:%M:%S"))
    else:
        live_note = tr("report.no_live")

    return ReportData(
        lang=tr.lang,
        rtl=tr.rtl,
        title=tr("report.title"),
        date_label=tr("report.date"),
        date_text=now.strftime("%Y-%m-%d %H:%M"),
        vehicle_title=tr("report.vehicle_section"),
        fields=fields,
        modules_title=tr("report.modules"),
        modules=[labels[k] for k in sorted(labels)],
        codes_title=tr("report.codes"),
        codes_note=codes_note,
        code_groups=groups,
        code_headers=(tr("report.col_code"), tr("report.col_module"), tr("report.col_desc")),
        live_title=tr("report.live"),
        live_note=live_note,
        live_rows=live_rows,
        live_headers=(tr("report.col_param"), tr("report.col_value"), tr("report.col_unit")),
        footer=tr("report.footer", version=__version__),
        page_label=tr("report.page", page="{page}"),
        vin_included=bool(include_vin and snapshot.vin),
        battery_warning=(tr("report.battery_no_power", voltage=f"{snapshot.battery:.2f}")
                         if battery_no_power(snapshot.battery) else None),
    )


def default_filename(now: datetime | None = None) -> str:
    now = now or datetime.now()
    return now.strftime("CarDiag_report_%Y%m%d_%H%M.pdf")
