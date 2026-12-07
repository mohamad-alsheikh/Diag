"""Run with:  python -m unittest discover -s tests -v"""

import unittest

from cardiag.obd import ObdClient, ObdCommunicationError, decode_dtc, describe
from cardiag.obd.dtc import encode_dtc, parse_dtc_response
from cardiag.obd.pids import PIDS, parse_support_bitmap
from cardiag.sim import SimulatedCanBus
from cardiag.transport import OBD_11BIT, IsoTp


class DtcTests(unittest.TestCase):
    def test_decode(self):
        self.assertEqual(decode_dtc(0x03, 0x01), "P0301")
        self.assertEqual(decode_dtc(0x41, 0x23), "C0123")
        self.assertEqual(decode_dtc(0x81, 0x00), "B0100")
        self.assertEqual(decode_dtc(0xC1, 0x00), "U0100")
        self.assertEqual(decode_dtc(0x1A, 0xBC), "P1ABC")

    def test_roundtrip(self):
        for code in ("P0301", "P2196", "U0100", "B1234", "C0035", "P3400"):
            self.assertEqual(decode_dtc(*encode_dtc(code)), code)

    def test_parse_with_and_without_count(self):
        self.assertEqual(parse_dtc_response(bytes.fromhex("43 02 03 01 01 71")), ["P0301", "P0171"])
        self.assertEqual(parse_dtc_response(bytes.fromhex("43 03 01 01 71")), ["P0301", "P0171"])
        self.assertEqual(parse_dtc_response(bytes.fromhex("43 00")), [])

    def test_describe(self):
        self.assertIn("misfire", describe("P0301").lower())
        self.assertIn("Manufacturer", describe("P1234"))


class PidTests(unittest.TestCase):
    def test_decoders(self):
        self.assertEqual(PIDS[0x0C].value(bytes([0x0C, 0x80])), 800)      # rpm
        self.assertEqual(PIDS[0x05].value(bytes([130])), 90)              # coolant
        self.assertEqual(PIDS[0x06].value(bytes([128])), 0.0)             # trim
        self.assertEqual(PIDS[0x42].value(bytes([0x37, 0x14])), 14.1)     # voltage

    def test_bitmap(self):
        s = parse_support_bitmap(0, bytes.fromhex("BE 1F A8 13"))
        self.assertTrue({0x01, 0x03, 0x04, 0x05, 0x06, 0x07, 0x0C, 0x0D, 0x20} <= s)
        self.assertNotIn(0x02, s)


class SimulatorTests(unittest.TestCase):
    def setUp(self):
        self.bus = SimulatedCanBus()
        self.obd = ObdClient(self.bus)
        self.obd.connect()

    def tearDown(self):
        self.obd.disconnect()

    def test_connect_finds_two_ecus(self):
        self.assertEqual(self.obd.ecus, [0x7E8, 0x7E9])
        self.assertEqual(self.obd.protocol.bitrate, 500_000)

    def test_vin_multiframe(self):
        self.assertEqual(self.obd.read_vin(), "JTDBR32E720123456")

    def test_ecu_names(self):
        names = self.obd.read_ecu_names()
        self.assertIn("ECM", names[0x7E8])

    def test_read_and_clear_dtcs(self):
        dtcs = {(d.code, d.kind, d.ecu_id) for d in self.obd.read_dtcs()}
        self.assertIn(("P0301", "Stored", 0x7E8), dtcs)
        self.assertIn(("P0420", "Pending", 0x7E8), dtcs)
        self.assertIn(("P0301", "Permanent", 0x7E8), dtcs)
        self.assertIn(("P0715", "Stored", 0x7E9), dtcs)
        res = self.obd.clear_dtcs()
        self.assertEqual(res, {0x7E8: "OK", 0x7E9: "OK"})
        kinds = {d.kind for d in self.obd.read_dtcs()}
        self.assertEqual(kinds, {"Permanent"})   # permanent codes survive a clear

    def test_supported_and_live(self):
        sup = self.obd.read_supported_pids()
        self.assertIn(0x0C, sup[0x7E8])
        self.assertIn(0x5C, sup[0x7E8])
        vals = self.obd.read_pids([0x0C, 0x05, 0x0D, 0x42, 0x10, 0x11, 0x5C, 0x46])
        self.assertEqual(len(vals), 8)
        self.assertTrue(500 < vals[0x0C] < 1100)

    def test_battery_voltage_is_available_from_simulator(self):
        self.assertAlmostEqual(self.obd.battery_voltage(), 12.4, delta=0.06)

    def test_connection_check_detects_vehicle_response_and_loss(self):
        self.assertTrue(self.obd.connection_check())
        self.bus.car_bitrate = 125_000
        self.assertFalse(self.obd.connection_check(timeout=0.05))

    def test_silent_dtc_requests_are_reported_as_communication_loss(self):
        from unittest.mock import patch
        with patch.object(self.obd.isotp, "request", return_value=[]):
            with self.assertRaises(ObdCommunicationError):
                self.obd.read_dtcs()

    def test_negative_dtc_replies_are_reported_as_refused(self):
        from unittest.mock import patch
        from cardiag.obd import ObdError
        from cardiag.transport import EcuResponse
        refused = [EcuResponse(0x7E8, b"\x7f\x03\x11")]
        with patch.object(self.obd.isotp, "request", return_value=refused):
            with self.assertRaises(ObdError) as caught:
                self.obd.read_dtcs()
        self.assertEqual(caught.exception.key, "codes_refused")
        from cardiag.gui.validation import translated_error_message
        from cardiag.i18n import Translator
        for lang in ("en", "ar"):
            tr = Translator(lang)
            self.assertEqual(translated_error_message(caught.exception, tr),
                             tr("errors.codes_refused"))

    def test_isotp_multiframe_send(self):
        # 10-byte request forces FF+CF; sim ignores it but it must not crash
        iso = IsoTp(self.bus, OBD_11BIT)
        with self.assertRaises(Exception):
            iso.request(bytes(10), ecu_id=0x7E8, timeout=0.2)


class AutoDetectTests(unittest.TestCase):
    def test_finds_250k(self):
        obd = ObdClient(SimulatedCanBus(bitrate=250_000))
        opt = obd.connect()
        self.assertEqual(opt.bitrate, 250_000)
        self.assertFalse(opt.addressing.extended)

    def test_no_car(self):
        from cardiag.obd import ObdError
        obd = ObdClient(SimulatedCanBus(bitrate=125_000))
        with self.assertRaises(ObdError):
            obd.connect()


class MultiPidFallbackTests(unittest.TestCase):
    def test_bad_multi_pid_replies_fall_back_and_remember_for_session(self):
        for mode in ("negative", "partial", "malformed"):
            with self.subTest(mode=mode):
                bus = SimulatedCanBus(multi_pid_mode=mode)
                obd = ObdClient(bus)
                obd.connect()
                try:
                    pids = [0x01, 0x03, 0x04, 0x05, 0x06, 0x07, 0x0B,
                            0x0C, 0x0D, 0x0E, 0x0F, 0x10, 0x11]
                    first = obd.read_pids(pids)
                    self.assertEqual(set(first), set(pids))
                    self.assertFalse(obd.multi_pid)
                    self.assertEqual(bus.multi_pid_requests, 1)

                    second = obd.read_pids(pids)
                    self.assertEqual(set(second), set(pids))
                    self.assertEqual(bus.multi_pid_requests, 1)
                finally:
                    obd.disconnect()

    def test_complete_multi_pid_reply_keeps_multi_pid_enabled(self):
        bus = SimulatedCanBus()
        obd = ObdClient(bus)
        obd.connect()
        try:
            pids = [0x0C, 0x05, 0x0D]
            self.assertEqual(set(obd.read_pids(pids)), set(pids))
            self.assertTrue(obd.multi_pid)
            self.assertEqual(bus.multi_pid_requests, 1)
        finally:
            obd.disconnect()

    def test_one_lost_reply_keeps_multi_pid_mode(self):
        bus = SimulatedCanBus()
        obd = ObdClient(bus)
        obd.connect()
        try:
            pids = [0x0C, 0x05, 0x0D, 0x04, 0x11, 0x06, 0x07, 0x0B]
            send = bus._send
            dropped = []

            def drop_first_multi_pid_request(frame):
                if not dropped and frame.data[0] > 2 and frame.data[1] == 0x01:
                    dropped.append(frame)      # the car never hears this one
                    return
                send(frame)

            bus._send = drop_first_multi_pid_request
            obd.read_pids(pids)                # this cycle loses its reply
            self.assertEqual(len(dropped), 1)
            self.assertTrue(obd.multi_pid)     # silence is not an incompatibility

            before = bus.multi_pid_requests
            self.assertEqual(set(obd.read_pids(pids)), set(pids))
            self.assertEqual(bus.multi_pid_requests - before, 2)   # still grouped
        finally:
            obd.disconnect()

    def test_stopped_read_cancels_without_waiting_for_timeout(self):
        import threading
        import time
        bus = SimulatedCanBus()
        obd = ObdClient(bus)
        obd.connect()
        try:
            bus.car_bitrate = 250_000  # simulate a disconnected vehicle
            stop = threading.Event()
            timer = threading.Timer(0.05, stop.set)
            timer.start()
            started = time.monotonic()
            result = obd.read_pids([0x0C, 0x05], cancel_event=stop)
            elapsed = time.monotonic() - started
            timer.cancel()
            self.assertEqual(result, {})
            self.assertLess(elapsed, 0.3)
            self.assertTrue(obd.multi_pid)  # A user stop is not an ECU incompatibility.
        finally:
            obd.disconnect()


if __name__ == "__main__":
    unittest.main()
