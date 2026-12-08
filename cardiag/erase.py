"""Quick Erase: clear the fault codes of every system that has codes, in one go.

It sends only the clear requests the program already has:
  * OBD2 Mode 04 (ObdClient.clear_dtcs), if an OBD2 system has codes,
  * the module clear (UDS 14 FF FF FF / KWP 14 FF 00) through services.check()
    with allow_clear, for each brand module that answered and has codes.
Then it reads the codes again (OBD2 Modes 03 / 07 / 0A and each cleared
module), so the window can show what is left.

Safety: run_quick_erase() refuses to run without confirmed=True. The window
calls it only after the battery check and the Quick Erase confirmation (see
gui/app.py quick_erase), like every other clear path. Modules whose codes
could not be read are left alone: we do not clear what we have not seen.

No window code here, so it is tested with the simulator.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .diag import OK, BlockedServiceError, ModuleResult, clear_module
from .diag.scan import scan_module
from .obd import ObdClient, ObdError
from .quickscan import SYS_FAULTS, ScanSummary

log = logging.getLogger("cardiag.erase")


@dataclass
class ErasePlan:
    systems: list[str] = field(default_factory=list)         # control units with codes, once each
    obd_systems: list[str] = field(default_factory=list)     # of those, the ones with OBD2 codes
    modules: list[ModuleResult] = field(default_factory=list)  # brand modules with codes
    counts: dict[str, int] = field(default_factory=dict)     # system name -> codes now

    @property
    def obd(self) -> bool:
        return bool(self.obd_systems)

    @property
    def empty(self) -> bool:
        return not self.obd_systems and not self.modules

    @property
    def includes_airbag(self) -> bool:
        return any(r.module.role == "airbag" for r in self.modules)

    @property
    def system_count(self) -> int:
        return len(self.systems)


def plan_quick_erase(summary: ScanSummary, module_results: list[ModuleResult] | None
                     ) -> ErasePlan:
    """Which systems Quick Erase would clear: those the summary shows with codes.

    One control unit can need both clears: the engine ECU, for example, has
    codes through OBD2 (Mode 04) and through the module scan (module clear)."""
    plan = ErasePlan()
    modules = {r.module.uid: r for r in module_results or ()}
    for row in summary.rows:
        if row.result != SYS_FAULTS or not row.count:
            continue
        clears = False
        if row.obd_ecu is not None and row.obd_count:
            plan.obd_systems.append(row.name)
            clears = True
        r = modules.get(row.module_uid) if row.module_uid is not None else None
        if r is not None and row.module_count and r.status == OK and r.protocol is not None:
            plan.modules.append(r)
            clears = True
        if clears:
            plan.systems.append(row.name)
            plan.counts[row.name] = row.count
    return plan


@dataclass
class EraseResult:
    obd_outcome: dict[int, str] | None = None     # Mode 04 answers per OBD2 module
    obd_error_key: str | None = None              # Mode 04 or the re-read failed
    dtcs: list | None = None                      # OBD2 codes read again
    modules: list[tuple[ModuleResult, str, ModuleResult | None]] = field(default_factory=list)
    # (module before, 'OK' / 'NRC:XX' / 'NO_ANSWER' / 'ERROR', module read again)


def run_quick_erase(obd: ObdClient, bus, brand, plan: ErasePlan, confirmed: bool
                    ) -> EraseResult:
    """Worker thread only (no Tk). 'confirmed' must come from the user's OK
    after the battery check."""
    if not confirmed:
        raise BlockedServiceError("Clearing codes needs the user's confirmation")
    out = EraseResult()
    if plan.obd:
        try:
            out.obd_outcome = obd.clear_dtcs()
        except ObdError as e:
            out.obd_error_key = e.key or "unexpected"
            log.warning("Quick Erase: OBD2 clear: %s", e)
    for result in plan.modules:
        try:
            outcome = clear_module(bus, result, confirmed=True)
        except Exception as e:                     # one module must not stop the rest
            log.warning("Quick Erase: %s: %s", result.module.key, e)
            outcome = "ERROR"
        try:
            fresh = scan_module(bus, result.module, brand.data_ids if brand else [])
        except Exception as e:
            log.warning("Quick Erase: re-read %s: %s", result.module.key, e)
            fresh = None
        out.modules.append((result, outcome, fresh))
    if plan.obd:
        try:
            out.dtcs = obd.read_dtcs()
        except ObdError as e:
            out.obd_error_key = out.obd_error_key or e.key or "unexpected"
            log.warning("Quick Erase: OBD2 re-read: %s", e)
    return out


def apply_result(module_results: list[ModuleResult] | None, result: EraseResult
                 ) -> list[ModuleResult] | None:
    """The module list with each cleared module replaced by its fresh read."""
    if module_results is None:
        return None
    fresh = {before.module.uid: after for before, _, after in result.modules if after}
    return [fresh.get(r.module.uid, r) for r in module_results]
