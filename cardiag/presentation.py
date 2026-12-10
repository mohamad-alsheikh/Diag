"""How things are shown to the technician: grouping, wording, number formats.

Shared by the window (gui/app.py) and the PDF report (report/). No tkinter
here, so all of it is covered by plain unit tests.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from .diag import ERROR, OK
from .i18n import Translator
from .obd import dtc as dtc_mod
from .obd.pids import PIDS, MonitorStatus
from .vehicle_ident import SRC_TECH, TECH, VehicleIdent

KIND_ORDER = ("Stored", "Pending", "Permanent")


# ---------------------------------------------------------------- modules
def module_label(ecu_id: int, reported_name: str | None, role: str | None,
                 tr: Translator) -> str:
    """'Engine (ECM) [7E8]'. Uses the name the module reported, if any."""
    if reported_name:
        name = reported_name
    elif role:
        name = tr(f"ecu.{role}")
    else:
        name = tr("ecu.generic")
    return f"{name} [{ecu_id:X}]"


# ---------------------------------------------------------------- fault codes
@dataclass
class CodeRow:
    code: str
    description: str
    status: str          # dtc.KNOWN / ENGLISH_ONLY / MANUFACTURER / UNKNOWN


@dataclass
class ModuleGroup:
    ecu_id: int
    label: str
    codes: list[CodeRow] = field(default_factory=list)


@dataclass
class KindGroup:
    kind: str
    title: str
    help: str
    modules: list[ModuleGroup] = field(default_factory=list)

    @property
    def count(self) -> int:
        return sum(len(m.codes) for m in self.modules)


def dtc_description(code: str, tr: Translator) -> tuple[str, str]:
    """Description in the selected language, never empty."""
    text, status = dtc_mod.lookup(code, tr.lang)
    if status == dtc_mod.KNOWN:
        return text, status
    if status == dtc_mod.ENGLISH_ONLY:
        return tr("codes.desc_english_only", text=text), status
    if status == dtc_mod.MANUFACTURER:
        return tr("codes.desc_manufacturer"), status
    return tr("codes.desc_unknown"), status


def group_dtcs(dtcs, tr: Translator, label_for, kinds=KIND_ORDER,
               help_prefix: str = "codes.group_help.",
               title_prefix: str = "codes.group_title.") -> list[KindGroup]:
    """Group codes by type (stored, pending, permanent), then by module.

    'label_for(ecu_id)' returns the module's display name. Every type is
    returned, even when empty, so the screen always shows all three.
    Duplicate codes (same code, type and module) are shown once.
    Module-scan codes use kinds=MODULE_KINDS (stored, pending, history).
    """
    groups = []
    for kind in kinds:
        g = KindGroup(kind, "", tr(help_prefix + kind))
        modules: dict[int, ModuleGroup] = {}
        seen = set()
        for d in dtcs:
            if d.kind != kind or (d.code, d.ecu_id) in seen:
                continue
            seen.add((d.code, d.ecu_id))
            mg = modules.get(d.ecu_id)
            if mg is None:
                mg = modules[d.ecu_id] = ModuleGroup(d.ecu_id, label_for(d.ecu_id))
            text, status = dtc_description(d.code, tr)
            mg.codes.append(CodeRow(d.code, text, status))
        g.modules = [modules[k] for k in sorted(modules)]
        for m in g.modules:
            m.codes.sort(key=lambda r: r.code)
        g.title = tr(title_prefix + kind, count=g.count)
        groups.append(g)
    return groups


def codes_summary(dtcs, tr: Translator) -> str:
    if not dtcs:
        return tr("codes.none_found")
    counts = {k: len({(d.code, d.ecu_id) for d in dtcs if d.kind == k}) for k in KIND_ORDER}
    return tr("codes.summary", stored=counts["Stored"], pending=counts["Pending"],
              permanent=counts["Permanent"])


# ---------------------------------------------------------------- module scan
MODULE_HELP = "modules.group_help."


def module_display_label(module, tr: Translator) -> str:
    """'ABS / VSC (skid control) [7B0/7B8] (unverified)'."""
    label = f"{module.name(tr.lang)} [{module.address_text}]"
    return label if module.verified else f"{label} {tr('modules.unverified_tag')}"


def module_status_text(result, tr: Translator) -> str:
    if result.status == OK:
        return tr("modules.status.ok")
    if result.status == ERROR:
        key = f"errors.{result.error_key}"
        detail = tr(key) if result.error_key and tr.has(key) else tr("errors.module_error")
        return f"{tr('modules.status.error')}: {detail}"
    return tr(f"modules.status.{result.status}")


def module_protocol_text(result, tr: Translator) -> str:
    return tr(f"modules.protocol.{result.protocol}") if result.protocol else "-"


def module_row(result, tr: Translator) -> tuple[str, str, str, str, str, str]:
    """(name, address, protocol, status, codes, data) for the module list."""
    m = result.module
    codes = str(len(result.dtcs)) if result.answered else "-"
    data = tr("modules.verified") if m.verified else tr("modules.unverified")
    return (m.name(tr.lang), m.address_text, module_protocol_text(result, tr),
            module_status_text(result, tr), codes, data)


def module_summary(results, tr: Translator) -> str:
    found = sum(1 for r in results if r.answered)
    codes = sum(len(r.dtcs) for r in results)
    return tr("modules.summary", found=found, total=len(results), codes=codes)


def module_dtcs(results) -> list:
    return [d for r in results for d in r.dtcs]


def module_clear_body(module, tr: Translator) -> list[tuple[str, str]]:
    """(style, text) lines of the 'clear this module's codes' confirmation.
    The engine adds the readiness / permanent-code items; the airbag (SRS)
    module gets a safety warning right below the introduction."""
    engine = module.role == "engine"
    body = [("intro", tr("clear.module_intro", module=module_display_label(module, tr)))]
    if module.role == "airbag":
        body.append(("warning", tr("clear.airbag_warning")))
    body += [("heading", tr("clear.erased_title")), ("item", tr("clear.module_erased"))]
    if engine:
        body.append(("item", tr("clear.erased_readiness")))
    body += [("item", tr("clear.module_lights")), ("heading", tr("clear.stays_title")),
             ("item", tr("clear.module_others"))]
    if engine:
        body.append(("item", tr("clear.stays_permanent")))
    body.append(("warning", tr("clear.conditions")))
    return body


def module_clear_result_body(module, outcome: str, fresh, line: str,
                             tr: Translator) -> list[tuple[str, str]]:
    """Result message after a module clear.

    'outcome' is 'OK', 'NRC:XX' or 'NO_ANSWER'; 'fresh' is the module read
    again right after the clear (a ModuleResult, or None if not read). For the
    airbag module the message explains when the clear did not work: refused,
    accepted but codes still there, or no answer when read again. 'NO_ANSWER'
    means the module did not respond at all, which is not a refusal."""
    body = [("normal", line)]
    if module.role != "airbag":
        return body
    if outcome == "NO_ANSWER":
        body.append(("warning", tr("clear.airbag_no_answer")))
    elif outcome != "OK":
        body.append(("warning", tr("clear.airbag_refused")))
    elif fresh is None or not fresh.answered:
        body.append(("warning", tr("clear.airbag_no_reread")))
    elif fresh.dtcs:
        body.append(("warning", tr("clear.airbag_codes_remain", count=len(fresh.dtcs))))
    return body


# ---------------------------------------------------------------- values
def pid_name(pid: int, tr: Translator) -> str:
    key = f"pid.{pid:02X}"
    text = tr(key)
    if text != key:
        return text
    p = PIDS.get(pid)
    return p.name if p else f"PID {pid:02X}"


def unit_name(unit: str, tr: Translator) -> str:
    if not unit:
        return ""
    key = f"unit.{unit}"
    text = tr(key)
    return unit if text == key else text


# what the car reports -> (setting, the choice that converts, new unit, convert)
CONVERSIONS = {
    "km": ("distance", "mi", "mi", lambda v: v * 0.621371),
    "km/h": ("distance", "mi", "mph", lambda v: v * 0.621371),
    "°C": ("temperature", "F", "°F", lambda v: v * 9 / 5 + 32),
    "kPa": ("pressure", "psi", "psi", lambda v: v * 0.145038),
}


def shown_unit(unit: str, prefs: dict) -> str:
    """The unit the window shows for a value the car reports in 'unit'."""
    conv = CONVERSIONS.get(unit)
    return conv[2] if conv and prefs.get(conv[0]) == conv[1] else unit


def convert_value(value, unit: str, prefs: dict):
    """A value from the car in the unit the technician picked in Settings
    (km -> miles, °C -> °F, kPa -> psi). Other values are left as they are."""
    conv = CONVERSIONS.get(unit)
    if conv is None or prefs.get(conv[0]) != conv[1] or isinstance(value, bool) \
            or not isinstance(value, (int, float)):
        return value
    return conv[3](value)


def format_value(value) -> str:
    """Numbers with sensible decimals; anything else as text."""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return "--"
        if value == int(value) and abs(value) >= 100:
            return str(int(value))
        a = abs(value)
        decimals = 0 if a >= 1000 else 1 if a >= 100 else 2 if a >= 1 or a == 0 else 3
        text = f"{value:.{decimals}f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text if text not in ("-0", "") else "0"
    return str(value)


def is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def mil_text(status, tr: Translator) -> str:
    if not isinstance(status, MonitorStatus):
        return "-" if status is None else str(status)
    state = tr("mil.on") if status.mil_on else tr("mil.off")
    return tr("mil.text", state=state, count=status.dtc_count)


def battery_text(volts, tr: Translator) -> str:
    if volts is None or not is_number(volts):
        return "--"
    return f"{volts:.2f} {unit_name('V', tr)}"


def battery_no_power(volts) -> bool:
    """0 V (or less) at the OBD connector: the port most likely has no power,
    so the number is not the real battery voltage."""
    return volts is not None and is_number(volts) and volts <= 0


# ---------------------------------------------------------------- one control unit
UNIT_KINDS = ("Stored", "Pending", "Permanent", "History")


def unit_status_text(row, tr: Translator) -> str:
    """'Faults found - 4 codes' under the unit's name."""
    text = tr(f"summary.result.{row.result}")
    if row.count is not None:
        one = "_one" if row.count == 1 else ""
        text = tr("autoscan.unit_status", result=text,
                  codes=tr(f"autoscan.unit_codes{one}", count=row.count))
    return text


def unit_list_status(row, tr: Translator) -> str:
    """The Auto scan List's status: 'Fault | 4' when the unit has codes,
    otherwise its result ('No codes', 'No answer', ...)."""
    if row.result == "faults" and row.count:
        return tr("autoscan.fault_count", count=row.count)
    return tr(f"summary.result.{row.result}")


def unit_list_codes(row, tr: Translator) -> list[tuple[str, str, str]]:
    """(code, description, type) for every code of one unit (OBD2 and module
    codes already merged), under its line in the Auto scan List and in the
    unit's Trouble codes table: stored, pending, permanent, history, then by code.
    A code read as two types is shown once per type."""
    seen, out = set(), []
    for kind in UNIT_KINDS:
        for d in sorted((d for d in row.codes if d.kind == kind), key=lambda d: d.code):
            if (d.code, kind) in seen:
                continue
            seen.add((d.code, kind))
            out.append((d.code, dtc_description(d.code, tr)[0], tr(f"kind.{kind}")))
    return out


def gearbox_text(transmission: str | None, tr: Translator) -> str | None:
    """NHTSA's 'Transmission Style' as one word: Automatic, Manual, CVT, ..."""
    t = (transmission or "").lower()
    if not t:
        return None
    for word, key in (("manual", "manual"), ("cvt", "cvt"), ("continuously", "cvt"),
                      ("dual", "dct"), ("dct", "dct"), ("automatic", "automatic")):
        if word in t:
            return tr(f"gearbox.{key}")
    return None


def units_count_text(summary, tr: Translator) -> str:
    """'6 control units - 12 codes' above the Control units tiles."""
    return tr("unitpage.count", units=len(summary.rows), codes=summary.total())


def unit_info_sections(row, result, obd_name: str | None, tr: Translator
                       ) -> tuple[list[tuple[str, list[tuple[str, str]]]], list[str]]:
    """ECU information of one control unit, from what was already read (no
    new request). row: quickscan.SystemRow; result: its ModuleResult or None;
    obd_name: the ECU name it gave over OBD2 (Mode 09), if any.
    Returns (sections, notes): sections are (title, [(label, value)]), the
    notes are muted lines (data source, verified or not)."""
    dash = "-"
    protocols = []
    if result is not None and result.protocol:
        protocols.append(tr(f"modules.protocol.{result.protocol}"))
    if row.obd_ecu is not None:
        protocols.append(tr("unitpage.protocol_obd"))
    unit = [(tr("unitpage.info_name"), row.name),
            (tr("unitpage.info_status"), unit_status_text(row, tr)),
            (tr("unitpage.info_address"), row.address),
            (tr("unitpage.info_protocol"), " + ".join(protocols) or dash)]
    sections = [(tr("unitpage.info_unit"), unit)]
    if row.obd_ecu is not None:
        sections.append((tr("unitpage.info_obd"), [
            (tr("unitpage.info_obd_reply"), f"{row.obd_ecu:X}"),
            (tr("unitpage.info_obd_name"), obd_name or dash)]))
    notes: list[str] = []
    if result is not None and result.answered:
        ident = [(d.name(tr.lang), value) for d, value in result.ident]
        sections.append((tr("modules.ident_title"), ident))
        if not ident:
            notes.append(tr("modules.no_ident"))
    if result is not None:
        m = result.module
        notes.append(tr("unitpage.verified") if m.verified else tr("unitpage.unverified"))
        notes.append(tr("modules.source", source=m.source))
        if m.notes:
            notes.append(m.notes)
    return sections, notes


def live_pids_for(supported: dict, ecu: int | None) -> list[int]:
    """The live-data PIDs one OBD2 unit said it supports (Mode 01), in order."""
    if ecu is None:
        return []
    return [pid for pid in sorted(supported.get(ecu, ())) if pid in PIDS and PIDS[pid].live]


def unit_clear_body(row, module, tr: Translator) -> list[tuple[str, str]]:
    """Confirmation for "Clear this unit's codes" on the unit page.

    row: the quickscan.SystemRow; module: its brand ModuleDef when the module
    clear is part of it, else None. The module dialog (with the airbag
    warning), or the OBD2 dialog, plus a note when the OBD2 clear (Mode 04)
    is used: it reaches every engine and emission unit at once."""
    obd = row.obd_ecu is not None and bool(row.obd_count)
    body = module_clear_body(module, tr) if module is not None else clear_explanation(tr)
    if obd:
        body.insert(1, ("warning", tr("unitpage.clear_obd_note")))
    return body


# battery icon in the step 3 header
BATTERY_OK, BATTERY_LOW, BATTERY_BAD = "ok", "low", "bad"
BATTERY_COLORS = {BATTERY_OK: "#16a34a", BATTERY_LOW: "#ea580c", BATTERY_BAD: "#dc2626"}


def battery_level(volts) -> str:
    """Green above 12.0 V, orange from 11.5 to 12.0 V, red below 11.5 V or
    when there is no reading."""
    if volts is None or not is_number(volts) or volts < 11.5:
        return BATTERY_BAD
    return BATTERY_LOW if volts <= 12.0 else BATTERY_OK


def odometer_text(km, tr: Translator, prefs: dict | None = None) -> str:
    """The header's 'ODO: 123,456 km' (or miles, from Settings); '--' when
    the car did not report it (PID A6 is missing on many cars)."""
    if km is None:
        value = "--"
    else:
        from .report.details import format_km
        prefs = prefs or {}
        value = (f"{format_km(convert_value(km, 'km', prefs))} "
                 f"{unit_name(shown_unit('km', prefs), tr)}")
    return tr("bar.odo", value=value)


def header_tips(tr: Translator, volts, vci_name: str | None, online: bool | None,
                protocol: str | None = None) -> dict[str, str]:
    """Hover texts of the three header icons. vci_name is None when no
    interface is connected; online is None until the first check is done.
    The protocol (e.g. CAN 11-bit 500 kbit/s) is added under the cable name."""
    level = battery_level(volts)
    value = battery_text(volts, tr)
    battery = (tr("header.battery_none") if value == "--"
               else tr(f"header.battery_{level}", value=value))
    vci = tr("header.vci_on", name=vci_name) if vci_name else tr("header.vci_off")
    if vci_name and protocol:
        vci += "\n" + tr("header.protocol", protocol=protocol)
    net = {True: "header.net_on", False: "header.net_off", None: "header.net_checking"}[online]
    return {"battery": battery, "vci": vci, "internet": tr(net)}


# ---------------------------------------------------------------- clear codes
def clear_explanation(tr: Translator) -> list[tuple[str, str]]:
    """Paragraphs for the clear-codes dialog as (style, text): style is
    'intro', 'heading', 'item' or 'warning'."""
    return [
        ("intro", tr("clear.intro")),
        ("heading", tr("clear.erased_title")),
        ("item", tr("clear.erased_codes")),
        ("item", tr("clear.erased_freeze")),
        ("item", tr("clear.erased_readiness")),
        ("heading", tr("clear.stays_title")),
        ("item", tr("clear.stays_permanent")),
        ("warning", tr("clear.conditions")),
    ]



# ---------------------------------------------------------------- Quick Erase
def quick_erase_body(plan, tr: Translator) -> list[tuple[str, str]]:
    """The one confirmation for Quick Erase (erase.ErasePlan): the systems that
    will be cleared, the airbag warning when the airbag module is one of them,
    and what is erased / what stays (as in the single clear dialogs)."""
    body = [("intro", tr("erase.intro", count=plan.system_count))]
    for name in plan.systems:          # one line per control unit, even with two clears
        body.append(("item", tr("erase.item", system=name, count=plan.counts.get(name, 0))))
    if plan.includes_airbag:
        body.append(("warning", tr("clear.airbag_warning")))
    body += [("heading", tr("clear.erased_title")), ("item", tr("erase.erased"))]
    if plan.obd:
        body.append(("item", tr("clear.erased_readiness")))
    body += [("item", tr("clear.module_lights")), ("heading", tr("clear.stays_title")),
             ("item", tr("erase.others"))]
    if plan.obd:
        body.append(("item", tr("clear.stays_permanent")))
    body.append(("warning", tr("clear.conditions")))
    return body


def quick_erase_result_body(result, after, tr: Translator, obd_label, outcome_text
                            ) -> list[tuple[str, str]]:
    """What Quick Erase did, then what is left after reading the codes again.

    result: erase.EraseResult; after: the ScanSummary built from the new reads;
    obd_label(ecu_id) and outcome_text('OK' / 'NRC:XX' / ...) come from the
    window, which knows the module names and the reply texts."""
    from .quickscan import SYS_ERROR, SYS_FAULTS     # quickscan imports this module
    body = [("heading", tr("erase.result_title"))]
    if result.obd_outcome is not None:
        if not result.obd_outcome:
            body.append(("normal", tr("clear.none_confirmed")))
        for ecu, outcome in result.obd_outcome.items():
            body.append(("normal", tr("clear.result_line", module=obd_label(ecu),
                                      result=outcome_text(outcome))))
    elif result.obd_error_key:
        body.append(("warning", tr("erase.obd_failed")))
    for before, outcome, fresh in result.modules:
        text = tr("errors.unexpected") if outcome == "ERROR" else outcome_text(outcome)
        line = tr("clear.result_line", module=module_display_label(before.module, tr),
                  result=text)
        body += module_clear_result_body(before.module, outcome, fresh, line, tr)
    body.append(("heading", tr("erase.left_title")))
    left = [r for r in after.rows if r.result == SYS_FAULTS]
    for r in left:
        body.append(("item", tr("erase.item", system=r.name, count=r.count)))
    unread = [r for r in after.rows if r.result == SYS_ERROR]
    for r in unread:
        body.append(("item", tr("erase.left_unknown", system=r.name)))
    if not left and not unread:
        body.append(("normal", tr("erase.none_left")))
    elif left:
        body.append(("normal", tr("erase.left_help")))
    return body

# ---------------------------------------------------------------- graph
class SeriesBuffer:
    """Recent (time, value) samples of one live value, for the graph."""

    def __init__(self, window_s: float = 60.0, max_points: int = 2000):
        self.window_s = window_s
        self.points: deque[tuple[float, float]] = deque(maxlen=max_points)

    def add(self, t: float, value) -> None:
        if is_number(value):
            self.points.append((t, float(value)))
        self._trim(t)

    def _trim(self, now: float) -> None:
        while self.points and now - self.points[0][0] > self.window_s:
            self.points.popleft()

    def clear(self) -> None:
        self.points.clear()

    def value_range(self) -> tuple[float, float] | None:
        if not self.points:
            return None
        vals = [v for _, v in self.points]
        return min(vals), max(vals)


def nice_ticks(lo: float, hi: float, count: int = 5) -> list[float]:
    """Round axis marks covering lo..hi (e.g. 0, 200, 400 ...)."""
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return [0.0, 1.0]
    if hi < lo:
        lo, hi = hi, lo
    if hi - lo < 1e-9:
        pad = abs(lo) * 0.1 or 1.0
        lo, hi = lo - pad, hi + pad
    raw = (hi - lo) / max(1, count - 1)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = math.floor(lo / step) * step
    end = math.ceil(hi / step) * step
    ticks = []
    v = start
    while v <= end + step * 1e-6 and len(ticks) < 50:
        ticks.append(round(v, 10))
        v += step
    return ticks


# ---------------------------------------------------------------- vehicle model (VIN decode)
def ident_engine_text(ident, tr: Translator) -> str | None:
    """'2.5L · 4 cyl. · A25A-FKS · Hybrid' from what NHTSA knows, or None.
    In Arabic the cylinders come first: next to '2.5L' the bidi rules would
    join '2.5L · 4' into one left-to-right run, away from its word."""
    if ident is None:
        return None
    cylinders = tr("ident.cylinders", count=ident.cylinders) if ident.cylinders else None
    parts = ([cylinders, ident.displacement_text] if tr.rtl
             else [ident.displacement_text, cylinders])
    parts.append(ident.engine_model)
    if ident.electric:
        parts.append(tr("ident.electric"))
    elif ident.hybrid:
        parts.append(tr("ident.hybrid"))
    elif ident.diesel:
        parts.append(tr("ident.diesel"))
    parts = [p for p in parts if p]
    return " · ".join(parts) or None


def car_info_text(make: str | None, ident, year, tr: Translator) -> str:
    """The footer's 'Toyota / Camry / 2.5L · 4 cyl. / 2018 / Automatic':
    what is known, in that order."""
    parts = [make]
    if ident is not None:
        parts += [ident.model, ident_engine_text(ident, tr)]
    parts.append(str(year) if year else None)
    if ident is not None:
        parts.append(gearbox_text(ident.transmission, tr))
    return " / ".join(p for p in parts if p) or "-"


def path_text(parts, rtl: bool = False) -> str:
    """The header's path, e.g. 'Toyota > Camry 2018 (Automatic) > Auto scan'.
    In Arabic the arrow points left (a plain '>' would point backwards)."""
    return (" ← " if rtl else " > ").join(p for p in parts if p)


def ident_source_text(state: str | None, tr: Translator, ident=None) -> str:
    """Where the model and engine on step 2 come from (or why they are
    missing). state is a vehicle_ident status, or None without a VIN. An
    ident the technician entered says so, whatever NHTSA answered."""
    if ident is not None and ident.source == SRC_TECH:
        state = TECH
    return tr(f"ident.state_{state}") if state else "-"


def engine_option_text(option, tr: Translator) -> str:
    """One line of the engine list in the "Model and engine" window, e.g.
    '2.5L · 4 cyl. · A25A-FKS · Hybrid' (vpic.catalog.EngineOption)."""
    ident = VehicleIdent(vin="", source="", engine_model=option.engine_model,
                         displacement_l=option.displacement_l,
                         cylinders=option.cylinders, fuel=option.fuel,
                         electrification=option.electrification)
    return ident_engine_text(ident, tr) or "-"


def engine_choice_text(choice, tr: Translator) -> str:
    """An engine line with the list it came from, e.g.
    '2.5L · 4 cyl. · A25A-FKS (Gulf list, draft)' (vehicle_lists.EngineChoice)."""
    origin = ("ident.origin_gulf_checked" if choice.verified else "ident.origin_gulf"
              ) if choice.origin == "gulf" else "ident.origin_nhtsa"
    return "%s (%s)" % (engine_option_text(choice.option, tr), tr(origin))


def vehicle_name(make: str | None, model: str | None) -> str | None:
    """'Toyota Camry'. The model is left out when the make already says it."""
    if make and model and model.lower() not in make.lower():
        return f"{make} {model}"
    return make or model
