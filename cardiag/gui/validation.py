"""Small, UI-independent validation helpers for the desktop interface.

Messages come from the translation files; without a translator they are English.
"""

from __future__ import annotations

import math

from ..i18n import Translator

LOW_BATTERY_WARNING_VOLTAGE = 12.0
LIVE_EMPTY_CYCLES_BEFORE_CHECK = 5
LIVE_EMPTY_GRACE_SECONDS = 2.0

_EN = None


def _english() -> Translator:
    global _EN
    if _EN is None:
        _EN = Translator("en")
    return _EN


def parse_poll_interval(value: str, tr: Translator | None = None) -> float:
    """Validate the live-data cycle interval in seconds."""
    tr = tr or _english()
    try:
        interval = float(value)
    except (TypeError, ValueError) as e:
        raise ValueError(tr("interval.invalid")) from e
    if not math.isfinite(interval) or not 0.2 <= interval <= 5.0:
        raise ValueError(tr("interval.range"))
    return interval


def battery_voltage_warning(voltage: float | None, tr: Translator | None = None) -> str | None:
    tr = tr or _english()
    if voltage is None:
        return tr("battery.unavailable")
    if voltage < LOW_BATTERY_WARNING_VOLTAGE:
        return tr("battery.low", voltage=f"{voltage:.2f}",
                  threshold=f"{LOW_BATTERY_WARNING_VOLTAGE:.1f}")
    return None


def live_data_loss_check_due(empty_cycles: int, empty_seconds: float) -> bool:
    """Wait at least five empty polls and two seconds before checking the link."""
    return (empty_cycles >= LIVE_EMPTY_CYCLES_BEFORE_CHECK and
            empty_seconds >= LIVE_EMPTY_GRACE_SECONDS)
