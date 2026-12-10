"""Module scan: ask every module listed in the brand data who is there.

For each module: find out whether it answers (UDS or KWP on CAN), then read
its fault codes and identification. A module that does not answer is normal
(not every car has every module) and is reported as such, not as an error.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from threading import Event
from typing import Callable

from ..obd.dtc import Dtc
from ..transport import CanBus, IsoTpError, RxFilter
from .brands import Brand, DataIdDef, ModuleDef
from .client import DiagClient, DiagError
from .services import BlockedServiceError

log = logging.getLogger("cardiag.scan")

OK = "ok"                    # answered, codes read
NO_ANSWER = "no_answer"      # nothing came back
ERROR = "error"              # answered, but something went wrong (see error_key)
NOT_SCANNED = "not_scanned"  # scan stopped before this module


@dataclass
class ModuleResult:
    module: ModuleDef
    status: str
    protocol: str | None = None
    dtcs: list[Dtc] = field(default_factory=list)
    ident: list[tuple[DataIdDef, str]] = field(default_factory=list)
    error_key: str | None = None

    @property
    def answered(self) -> bool:
        return self.status in (OK, ERROR) and self.protocol is not None


def check_bus(bus: CanBus, brand: Brand) -> None:
    """The module scan uses the bus the OBD connection already opened."""
    if not bus.is_open:
        raise DiagError("Not connected", key="not_connected")
    if bus.extended != brand.extended_ids or (brand.bitrate and bus.bitrate != brand.bitrate):
        raise DiagError(f"{brand.key} modules need {brand.bitrate} bit/s, "
                        f"{29 if brand.extended_ids else 11}-bit IDs", key="scan_wrong_bus")


def scan_module(bus: CanBus, module: ModuleDef, data_ids) -> ModuleResult:
    client = DiagClient(bus, module)
    try:
        protocol = client.detect()
    except (DiagError, IsoTpError) as e:
        log.warning("Module %s: %s", module.key, e)
        return ModuleResult(module, ERROR, error_key=getattr(e, "key", "module_error"))
    if protocol is None:
        log.info("Module %s (%s): no answer", module.key, module.address_text)
        return ModuleResult(module, NO_ANSWER)
    result = ModuleResult(module, OK, protocol)
    try:
        result.dtcs = client.read_dtcs()
    except (DiagError, IsoTpError, BlockedServiceError) as e:
        log.warning("Module %s: reading codes failed: %s", module.key, e)
        result.status = ERROR
        result.error_key = getattr(e, "key", "module_error")
    try:
        result.ident = client.read_identification(list(data_ids))
    except (DiagError, IsoTpError) as e:
        log.info("Module %s: identification failed: %s", module.key, e)
    log.info("Module %s (%s): %s, %d code(s)", module.key, module.address_text,
             protocol.upper(), len(result.dtcs))
    return result


def scan_modules(bus: CanBus, brand: Brand, cancel_event: Event | None = None,
                 progress: Callable[[int, int, ModuleDef], None] | None = None
                 ) -> list[ModuleResult]:
    check_bus(bus, brand)
    mask = 0x1FFFFFFF if brand.extended_ids else 0x7FF
    bus.add_rx_filters([RxFilter(m.response_id, mask) for m in brand.modules])
    results = []
    total = len(brand.modules)
    for i, module in enumerate(brand.modules):
        if cancel_event is not None and cancel_event.is_set():
            results.append(ModuleResult(module, NOT_SCANNED))
            continue
        if progress:
            progress(i, total, module)
        results.append(scan_module(bus, module, brand.data_ids))
    return results


def rescan_module(bus: CanBus, brand: Brand, module: ModuleDef) -> ModuleResult:
    """Read one module again (the unit page's Read button): the same
    read-only requests as the scan, for this module only."""
    check_bus(bus, brand)
    mask = 0x1FFFFFFF if brand.extended_ids else 0x7FF
    bus.add_rx_filters([RxFilter(module.response_id, mask)])
    return scan_module(bus, module, brand.data_ids)


def clear_module(bus: CanBus, result: ModuleResult, confirmed: bool) -> str:
    """Clear one module's codes (after the user's confirmation and battery check)."""
    client = DiagClient(bus, result.module)
    client.protocol = result.protocol
    if client.protocol is None:
        raise DiagError("Module was not found in the scan", key="module_error")
    return client.clear_dtcs(confirmed)
