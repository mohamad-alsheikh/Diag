"""How things are shown to the technician: grouping, wording, number formats.

Shared by the window (gui/app.py) and the PDF report (report/). No tkinter
here, so all of it is covered by plain unit tests.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from .i18n import Translator
from .obd import dtc as dtc_mod
from .obd.pids import PIDS, MonitorStatus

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


def group_dtcs(dtcs, tr: Translator, label_for) -> list[KindGroup]:
    """Group codes by type (stored, pending, permanent), then by module.

    'label_for(ecu_id)' returns the module's display name. Every type is
    returned, even when empty, so the screen always shows all three.
    Duplicate codes (same code, type and module) are shown once.
    """
    groups = []
    for kind in KIND_ORDER:
        g = KindGroup(kind, "", tr(f"codes.group_help.{kind}"))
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
        g.title = tr(f"codes.group_title.{kind}", count=g.count)
        groups.append(g)
    return groups


def codes_summary(dtcs, tr: Translator) -> str:
    if not dtcs:
        return tr("codes.none_found")
    counts = {k: len({(d.code, d.ecu_id) for d in dtcs if d.kind == k}) for k in KIND_ORDER}
    return tr("codes.summary", stored=counts["Stored"], pending=counts["Pending"],
              permanent=counts["Permanent"])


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
