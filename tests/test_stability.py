import unittest
from unittest.mock import Mock, patch

from cardiag.gui.validation import (
    battery_voltage_warning,
    live_data_loss_check_due,
    parse_poll_interval,
)
from cardiag.transport.j2534_bus import J2534CanBus


class PollIntervalTests(unittest.TestCase):
    def test_accepts_default_and_upper_bound(self):
        self.assertEqual(parse_poll_interval("0.2"), 0.2)
        self.assertEqual(parse_poll_interval("5.0"), 5.0)

    def test_rejects_invalid_intervals(self):
        for value in ("", "abc", "0.19", "5.01", "nan", "inf"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_poll_interval(value)


class BatteryWarningTests(unittest.TestCase):
    def test_warns_when_voltage_is_unavailable_or_below_threshold(self):
        self.assertIn("could not report", battery_voltage_warning(None))
        self.assertIn("low", battery_voltage_warning(11.9).lower())

    def test_does_not_warn_at_or_above_threshold(self):
        self.assertIsNone(battery_voltage_warning(12.0))
        self.assertIsNone(battery_voltage_warning(12.6))


class LiveDataLossThresholdTests(unittest.TestCase):
    def test_requires_both_minimum_cycles_and_grace_period(self):
        self.assertFalse(live_data_loss_check_due(5, 1.99))
        self.assertFalse(live_data_loss_check_due(4, 2.0))
        self.assertTrue(live_data_loss_check_due(5, 2.0))
        self.assertTrue(live_data_loss_check_due(8, 3.0))


class J2534ShutdownTests(unittest.TestCase):
    @patch("cardiag.transport.j2534_bus.J2534Device")
    def test_shutdown_disconnects_channel_and_closes_device(self, device_type):
        device = device_type.return_value
        device.read_version.return_value = {"api": "04.04"}
        channel = Mock()
        device.connect.return_value = channel

        bus = J2534CanBus("mock-j2534.dll", "Mock device")
        bus.open(500_000, False, [])
        bus.shutdown()

        channel.disconnect.assert_called_once_with()
        device.close.assert_called_once_with()
        self.assertFalse(bus.is_open)


if __name__ == "__main__":
    unittest.main()
