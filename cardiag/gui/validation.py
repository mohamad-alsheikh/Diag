"""Small, UI-independent validation helpers for the desktop interface."""

import math


LOW_BATTERY_WARNING_VOLTAGE = 12.0
LIVE_EMPTY_CYCLES_BEFORE_CHECK = 5
LIVE_EMPTY_GRACE_SECONDS = 2.0


def parse_poll_interval(value: str) -> float:
    """Validate the live-data cycle interval in seconds."""
    try:
        interval = float(value)
    except (TypeError, ValueError) as e:
        raise ValueError("Enter a cycle interval from 0.2 to 5.0 seconds.") from e
    if not math.isfinite(interval) or not 0.2 <= interval <= 5.0:
        raise ValueError("The cycle interval must be from 0.2 to 5.0 seconds.")
    return interval


def battery_voltage_warning(voltage: float | None) -> str | None:
    if voltage is None:
        return ("The interface could not report battery voltage. Verify the battery is stable "
                "before clearing codes. Continue anyway?")
    if voltage < LOW_BATTERY_WARNING_VOLTAGE:
        return (f"Battery voltage is low ({voltage:.2f} V; warning threshold "
                f"{LOW_BATTERY_WARNING_VOLTAGE:.1f} V). Stabilize or charge the battery "
                "before clearing codes. Continue anyway?")
    return None


def live_data_loss_check_due(empty_cycles: int, empty_seconds: float) -> bool:
    """Wait at least five empty polls and two seconds before checking the link."""
    return (empty_cycles >= LIVE_EMPTY_CYCLES_BEFORE_CHECK and
            empty_seconds >= LIVE_EMPTY_GRACE_SECONDS)
