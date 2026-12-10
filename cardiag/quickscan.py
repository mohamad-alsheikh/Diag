"""Quick Scan: session states, the scan itself and the "systems scanned" summary.

Read-only. Quick Scan only uses requests the program already sends:
  * vehicle info (the same reads as on connect: Mode 09 VIN / ECU names,
    supported PIDs, battery, warning light),
  * OBD2 fault codes (Modes 03, 07, 0A),
  * for a brand with module data (Toyota), the existing module scan.
In generic OBD2 mode the module scan is never called.

No window code here, so all of it is tested with the simulator.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from threading import Event
from typing import Callable

from .diag import ERROR, MODULE_KINDS, NO_ANSWER, NOT_SCANNED, OK, ModuleResult
from .diag import scan_modules as run_module_scan
from .i18n import Translator
from .obd import ObdClient, ObdCommunicationError, ObdError
from .obd.dtc import Dtc
from .obd.pids import MonitorStatus
from .presentation import KIND_ORDER, module_label, module_status_text

log = logging.getLogger("cardiag.quickscan")

# ---------------------------------------------------------------- session states
DISCONNECTED = "disconnected"
CONNECTING = "connecting"
CONNECTED = "connected"
IDENTIFYING = "identifying"
SCANNING = "scanning"
COMPLETE = "complete"
PARTIAL = "partial"
FAILED = "failed"
STATES = (DISCONNECTED, CONNECTING, CONNECTED, IDENTIFYING, SCANNING, COMPLETE, PARTIAL, FAILED)
BUSY_STATES = (CONNECTING, IDENTIFYING, SCANNING)


@dataclass(frozen=True)
class SessionStatus:
    """What the session status bar shows. 'detail' is already translated;
    'next_key' replaces the state's usual next action (e.g. after a lost
    connection the next step is to check the cable, not to scan again)."""
    state: str = DISCONNECTED
    detail: str = ""
    next_key: str | None = None

    @property
    def busy(self) -> bool:
        return self.state in BUSY_STATES


def status_texts(status: SessionStatus, tr: Translator) -> tuple[str, str]:
    """(message, next action) for the status bar, both translated."""
    message = tr(f"session.state.{status.state}")
    if status.detail:
        message = tr("session.with_detail", message=message, detail=status.detail)
    return message, tr(status.next_key or f"session.next.{status.state}")


# ---------------------------------------------------------------- the scan
IDENTIFY, OBD_CODES, MODULES = "identify", "obd", "modules"


@dataclass
class QuickScanResult:
    info: dict | None = None
    dtcs: list | None = None              # OBD2 codes, None if not read
    obd_error_key: str | None = None      # why the OBD2 codes could not be read
    modules: list[ModuleResult] | None = None
    cancelled: bool = False
    connection_lost: bool = False
    used_module_scan: bool = False


def scan_steps(brand) -> tuple[str, ...]:
    """The steps Quick Scan runs: the module scan only for a brand with module data."""
    return (IDENTIFY, OBD_CODES, MODULES) if brand is not None else (IDENTIFY, OBD_CODES)


def progress_fraction(step: str, n: int, total: int, steps: tuple[str, ...]) -> float:
    """How far the scan is (0..1) when 'step' starts, for the progress bar.
    For the module step, n is the module about to be read (1..total)."""
    if MODULES not in steps:
        return {IDENTIFY: 0.0, OBD_CODES: 0.5}.get(step, 1.0)
    if step == IDENTIFY:
        return 0.0
    if step == OBD_CODES:
        return 0.1
    if step == MODULES and total:
        return 0.2 + 0.8 * max(0, n - 1) / total
    return 1.0


def run_quick_scan(obd: ObdClient, bus, brand, identify: Callable[[ObdClient], dict],
                   cancel: Event | None = None,
                   progress: Callable[[str, object, int, int], None] | None = None
                   ) -> QuickScanResult:
    """Run on the worker thread (no Tk here). progress(step, module, n, total);
    module and the numbers are only given for the module step."""
    cancel = cancel or Event()
    out = QuickScanResult()
    steps = scan_steps(brand)

    def report(step, name=None, n=0, total=0):
        if progress:
            progress(step, name, n, total)

    if cancel.is_set():
        out.cancelled = True
        return out
    report(IDENTIFY)
    out.info = identify(obd)

    if cancel.is_set():
        out.cancelled = True
        return out
    report(OBD_CODES)
    try:
        out.dtcs = obd.read_dtcs()
    except ObdCommunicationError as e:
        out.obd_error_key = e.key
        out.connection_lost = True
        log.warning("Quick Scan: OBD2 codes: %s", e)
        return out                        # nothing answers: no module scan either
    except ObdError as e:
        out.obd_error_key = e.key or "unexpected"
        log.warning("Quick Scan: OBD2 codes: %s", e)

    if MODULES not in steps:
        return out
    if cancel.is_set():
        out.cancelled = True
        return out
    out.used_module_scan = True

    def module_progress(i, total, module):
        report(MODULES, module, i + 1, total)

    out.modules = run_module_scan(bus, brand, cancel, module_progress)
    out.cancelled = cancel.is_set()
    # A module that did not answer is normal. But if the car stopped answering
    # altogether, those silences mean nothing: call them "not scanned".
    if any(r.status == NO_ANSWER for r in out.modules) and not _still_there(obd):
        out.connection_lost = True
        out.modules = [ModuleResult(r.module, NOT_SCANNED) if r.status == NO_ANSWER else r
                       for r in out.modules]
    return out


def _still_there(obd: ObdClient) -> bool:
    try:
        return obd.connection_check(timeout=0.5)
    except Exception:
        return False


def scan_outcome(result: QuickScanResult) -> str:
    """COMPLETE, PARTIAL or FAILED."""
    obd_ok = result.dtcs is not None
    modules = result.modules or []
    if result.cancelled:                  # the user stopped it: not a failure
        return PARTIAL
    if not obd_ok and not any(r.answered for r in modules):
        return FAILED
    if (result.cancelled or result.connection_lost or not obd_ok
            or any(r.status in (ERROR, NOT_SCANNED) for r in modules)):
        return PARTIAL
    return COMPLETE


# ---------------------------------------------------------------- summary
# result of one system, as shown in the summary
SYS_OK = "ok"                 # answered, no codes (green check, 0)
SYS_FAULTS = "faults"         # answered, codes found (red, count)
SYS_NO_ANSWER = "no_answer"   # asked, nothing came back (grey) - never "not equipped"
SYS_NOT_SCANNED = "not_scanned"
SYS_ERROR = "error"           # answered, but its codes could not be read


ALL_KINDS = ("Stored", "Pending", "Permanent", "History")   # OBD2 and module kinds
# when OBD2 and the module scan disagree about one control unit, the more
# important result wins
RESULT_RANK = (SYS_FAULTS, SYS_ERROR, SYS_OK, SYS_NO_ANSWER, SYS_NOT_SCANNED)


def code_count(dtcs, kinds, ecu_id: int | None = None) -> int:
    """Codes as the details list shows them: one row per code, type and module."""
    return len({(d.code, d.kind, d.ecu_id) for d in dtcs
                if d.kind in kinds and (ecu_id is None or d.ecu_id == ecu_id)})


def merge_codes(*lists, ecu_id: int) -> list:
    """One list of a control unit's codes from OBD2 and the module scan:
    a code with the same type is kept once ('active' if either said so)."""
    out: dict[tuple[str, str], Dtc] = {}
    for dtcs in lists:
        for d in dtcs or ():
            if d.kind not in ALL_KINDS:
                continue
            key = (d.code, d.kind)
            if key in out:
                out[key].active = out[key].active or getattr(d, "active", False)
            else:
                out[key] = replace(d, ecu_id=ecu_id, active=getattr(d, "active", False))
    return list(out.values())


@dataclass
class SystemRow:
    """One control unit. OBD2 and the module scan can both reach the same unit
    (e.g. the engine ECU answers OBD2 on 7E8 and the module scan on 7E0/7E8):
    then it is one row with both parts and their codes merged."""
    section: str                 # "modules" if the brand module list has it, else "obd"
    target: int                  # the module's uid, or the OBD2 reply address
    name: str
    address: str
    result: str
    count: int | None            # None when the codes were not read
    note: str = ""               # translated, e.g. why reading failed
    answered: bool = False       # the system replied during the scan
    obd_ecu: int | None = None   # OBD2 reply address, if it answers OBD2
    module_uid: int | None = None  # brand module, if the module list has it
    codes: list = field(default_factory=list)   # merged codes, no duplicates
    obd_count: int | None = None     # codes seen through OBD2 (None: not read / no OBD2)
    module_count: int | None = None  # codes seen by the module scan
    mil_on: bool = False             # its check-engine light is on (OBD2 PID 01)
    full_name: str = ""              # long name with the short one, for the List

    @property
    def key(self) -> str:
        return f"{self.section}:{self.target:X}"


@dataclass
class ScanSummary:
    rows: list[SystemRow] = field(default_factory=list)

    def section(self, name: str) -> list[SystemRow]:
        return [r for r in self.rows if r.section == name]

    def row(self, key: str | None) -> SystemRow | None:
        return next((r for r in self.rows if r.key == key), None)

    def total(self, section: str | None = None) -> int:
        return sum(r.count or 0 for r in self.rows if section in (None, r.section))

    @property
    def with_faults(self) -> int:
        return sum(1 for r in self.rows if r.result == SYS_FAULTS)

    @property
    def answered(self) -> int:
        return sum(1 for r in self.rows if r.answered)


def _same_unit(ecu_id: int, module) -> bool:
    """An OBD2 reply address and a brand module are the same control unit
    when the module answers on that address (normal addressing only)."""
    return module.rx_ext is None and module.response_id == ecu_id


def build_summary(info: dict | None, dtcs, obd_error_key: str | None,
                  modules: list[ModuleResult] | None, brand, tr: Translator) -> ScanSummary:
    """Every control unit that was (or would be) asked, with its result, as
    ONE list: a unit reached by OBD2 and by the module scan is one row.

    OBD2 units are the modules that answered OBD2 on connect. Brand modules
    come from the module scan, or from the brand file as "not scanned" yet."""
    obd_parts: list[tuple[int, str, str, int | None, str, bool, list]] = []
    ecus = list((info or {}).get("ecus") or [])
    known = {e for e, *_ in ecus}
    for d in dtcs or ():
        if d.ecu_id not in known:                  # answered codes only, not on connect
            known.add(d.ecu_id)
            ecus.append((d.ecu_id, None, None, 0))
    full: dict[int, str] = {}
    for ecu_id, name, role, _ in ecus:
        label = module_label(ecu_id, name, role, tr).rsplit(" [", 1)[0]
        full[ecu_id] = (label if name or not role or not tr.has(f"ecu.{role}_full")
                        else tr(f"ecu.{role}_full"))
        if dtcs is None:
            if obd_error_key == "codes_no_response":
                result = SYS_NO_ANSWER
            elif obd_error_key:
                result = SYS_ERROR
            else:
                result = SYS_NOT_SCANNED
            note = tr(f"errors.{obd_error_key}") if obd_error_key and tr.has(
                f"errors.{obd_error_key}") else ""
            obd_parts.append((ecu_id, label, result, None, note, False, []))
            continue
        own = [d for d in dtcs if d.ecu_id == ecu_id and d.kind in KIND_ORDER]
        n = code_count(own, KIND_ORDER)
        obd_parts.append((ecu_id, label, SYS_FAULTS if n else SYS_OK, n, "", True, own))

    module_parts = []
    if brand is not None:
        results = modules if modules is not None else [
            ModuleResult(m, NOT_SCANNED) for m in brand.modules]
        for r in results:
            if r.status == OK:
                n = code_count(r.dtcs, MODULE_KINDS)
                part = (SYS_FAULTS if n else SYS_OK, n, "", True,
                        [d for d in r.dtcs if d.kind in MODULE_KINDS])
            elif r.status == ERROR:
                part = (SYS_ERROR, None, module_status_text(r, tr), r.answered, [])
            elif r.status == NO_ANSWER:
                part = (SYS_NO_ANSWER, None, "", False, [])
            else:
                part = (SYS_NOT_SCANNED, None, "", False, [])
            module_parts.append((r.module, part))

    summary = ScanSummary()
    used: set[int] = set()
    for ecu_id, label, result, n, note, answered, own in obd_parts:
        match = next(((m, p) for m, p in module_parts
                      if m.uid not in used and _same_unit(ecu_id, m)), None)
        if match is None:
            summary.rows.append(SystemRow("obd", ecu_id, label, f"{ecu_id:X}", result, n, note,
                                          answered, obd_ecu=ecu_id, codes=list(own),
                                          obd_count=n))
            continue
        m, (m_result, m_n, m_note, m_answered, m_codes) = match
        used.add(m.uid)
        codes = merge_codes(own, m_codes, ecu_id=m.uid)
        best = min((result, m_result), key=RESULT_RANK.index)
        counted = n is not None or m_n is not None
        if best == SYS_FAULTS or (counted and best == SYS_OK):
            best = SYS_FAULTS if codes else SYS_OK
        summary.rows.append(SystemRow(
            "modules", m.uid, m.name(tr.lang), m.address_text, best,
            len(codes) if counted else None,
            " / ".join(x for x in (note, m_note) if x), answered or m_answered,
            obd_ecu=ecu_id, module_uid=m.uid, codes=codes, obd_count=n, module_count=m_n))
    for m, (m_result, m_n, m_note, m_answered, m_codes) in module_parts:
        if m.uid in used:
            continue
        summary.rows.append(SystemRow("modules", m.uid, m.name(tr.lang), m.address_text,
                                      m_result, m_n, m_note, m_answered, module_uid=m.uid,
                                      codes=merge_codes(m_codes, ecu_id=m.uid),
                                      module_count=m_n))
    for row in summary.rows:
        if row.module_uid is not None and brand is not None:
            m = next((m for m in brand.modules if m.uid == row.module_uid), None)
            row.full_name = m.full_name(tr.lang) if m else row.name
        else:
            row.full_name = full.get(row.obd_ecu, row.name)
    # only after the codes were read: before a scan nothing is shown
    mil_ecu = _mil_ecu(info) if dtcs is not None else None
    if mil_ecu is not None:
        for row in summary.rows:
            if row.obd_ecu == mil_ecu:
                row.mil_on = True
    return summary


def _mil_ecu(info: dict | None) -> int | None:
    """The OBD2 address of the unit whose check-engine light is on, or None.
    The light comes from the engine unit's PID 01 (read on Connect and by
    Quick Scan): the unit itself decides which faults turn it on."""
    info = info or {}
    status = info.get("mil")
    if not isinstance(status, MonitorStatus) or not status.mil_on:
        return None
    if info.get("mil_ecu") is not None:
        return info["mil_ecu"]
    return next((e for e, _, role, _ in info.get("ecus") or () if role == "engine"), None)
