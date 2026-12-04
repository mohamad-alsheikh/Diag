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
    if voltage <= 0:
        return tr("battery.obd_no_power", voltage=f"{voltage:.2f}")
    if voltage < LOW_BATTERY_WARNING_VOLTAGE:
        return tr("battery.low", voltage=f"{voltage:.2f}",
                  threshold=f"{LOW_BATTERY_WARNING_VOLTAGE:.1f}")
    return None


def live_data_loss_check_due(empty_cycles: int, empty_seconds: float) -> bool:
    """Wait at least five empty polls and two seconds before checking the link."""
    return (empty_cycles >= LIVE_EMPTY_CYCLES_BEFORE_CHECK and
            empty_seconds >= LIVE_EMPTY_GRACE_SECONDS)


def translated_error_message(error: Exception, tr: Translator) -> str:
    """Return a safe localized UI message; technical details stay in the log."""
    key = getattr(error, "key", None)
    if key and tr.has(f"errors.{key}"):
        return tr(f"errors.{key}")
    return tr("errors.unexpected")


def report_error_message(error: Exception, tr: Translator) -> str:
    """Localize report failures without exposing exception or filesystem text."""
    key = getattr(error, "key", None)
    if key and tr.has(f"report.{key}"):
        return tr(f"report.{key}")
    return tr("report.failed")


def j2534_discovery_notice(device_count: int, tr: Translator) -> str | None:
    """Explain an empty Windows J2534 registry scan in the selected language."""
    return tr("device.no_j2534") if device_count == 0 else None


def clear_result_text(result: str, tr: Translator) -> str:
    """Translate the stable `NRC:XX` result token returned by clear_dtcs()."""
    if result == "OK":
        return tr("clear.result_ok")
    if result == "NO_ANSWER":
        return tr("clear.no_answer")
    if result.startswith("NRC:"):
        try:
            code = int(result[4:], 16)
        except ValueError:
            code = -1
        key = f"errors.nrc.{code:02X}"
        if tr.has(key):
            return tr(key)
        return tr("errors.nrc_unknown", code=f"0x{code:02X}" if code >= 0 else "?")
    return tr("errors.unexpected")
