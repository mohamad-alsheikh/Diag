"""UDS / KWP-on-CAN module scan: safety list, brand data, parsing, extended
ISO-TP addressing, the scan on the simulator, module clear and the report.

Run with:  python -m unittest discover -s tests -v
"""

import copy
import dataclasses
import os
import tempfile
import unittest
from collections import deque
from datetime import datetime
from unittest.mock import Mock, patch

from cardiag.diag import (ERROR, NO_ANSWER, NOT_SCANNED, OK, BlockedServiceError,
                          BrandDataError, DiagClient, DiagError, ModuleResult, clear_module,
                          load_brand, scan_modules)
from cardiag.diag import services
from cardiag.diag.brands import list_brands, parse_brand
from cardiag.diag.client import (MODULE_KINDS, decode_value, kwp_kind, parse_kwp_dtcs,
                                 parse_uds_dtc_status, parse_uds_dtcs, uds_kind)
from cardiag.diag.scan import check_bus, scan_module
from cardiag.i18n import Translator
from cardiag.obd import dtc as dtc_mod
from cardiag.obd.dtc import Dtc, encode_dtc
from cardiag.presentation import (module_clear_body, module_clear_result_body,
                                  module_display_label, module_row, module_status_text,
                                  module_summary)
from cardiag.report import SessionSnapshot, build_report, write_pdf
from cardiag.sim import SimulatedCanBus
from cardiag.transport import CanBus, CanFrame, IsoTp, RxFilter, physical
from cardiag.transport.j2534_bus import J2534CanBus

NOW = datetime(2026, 12, 4, 10, 0)


def open_sim(**kw) -> SimulatedCanBus:
    bus = SimulatedCanBus(**kw)
    bus.open(500_000, False, [RxFilter(0x7E8, 0x7F8)])
    return bus


def dtc_bytes(code: str) -> bytes:
    return bytes(encode_dtc(code))


# ---------------------------------------------------------------- safety list
class ServiceWhitelistTests(unittest.TestCase):
    def test_writing_programming_and_unlocking_are_blocked(self):
        for protocol in services.PROTOCOLS:
            for sid in (0x27, 0x2E, 0x31, 0x34, 0x36, 0x11, 0x3B, 0x3D, 0x2F, 0x85, 0x28):
                with self.subTest(protocol=protocol, sid=hex(sid)):
                    with self.assertRaises(BlockedServiceError):
                        services.check(protocol, bytes([sid, 0x01, 0x00]))
                    with self.assertRaises(BlockedServiceError):     # even with allow_clear
                        services.check(protocol, bytes([sid, 0x01]), allow_clear=True)

    def test_only_default_and_extended_sessions(self):
        services.check("uds", b"\x10\x01")
        services.check("uds", b"\x10\x03")
        for sub in (0x02, 0x04, 0x40, 0x60):          # programming, safety, OEM sessions
            with self.assertRaises(BlockedServiceError):
                services.check("uds", bytes([0x10, sub]))
        services.check("kwp", b"\x10\x81")
        for sub in (0x85, 0x86, 0x92):                # KWP programming / OEM sessions
            with self.assertRaises(BlockedServiceError):
                services.check("kwp", bytes([0x10, sub]))
        with self.assertRaises(BlockedServiceError):
            services.check("uds", b"\x10")            # no sub-function at all

    def test_read_services_pass(self):
        for payload in (b"\x19\x02\xFF", b"\x19\x01\xFF", b"\x22\xF1\x90", b"\x3E\x00"):
            services.check("uds", payload)
        for payload in (b"\x18\x02\xFF\x00", b"\x1A\x90", b"\x21\x01", b"\x3E\x01"):
            services.check("kwp", payload)
        with self.assertRaises(BlockedServiceError):
            services.check("uds", b"\x19\x14")          # not on the read list
        with self.assertRaises(BlockedServiceError):
            services.check("uds", b"")
        with self.assertRaises(BlockedServiceError):
            services.check("k-line", b"\x22\xF1\x90")

    def test_clear_needs_allow_clear(self):
        for protocol, payload in (("uds", b"\x14\xFF\xFF\xFF"), ("kwp", b"\x14\xFF\x00")):
            with self.assertRaises(BlockedServiceError):
                services.check(protocol, payload)
            services.check(protocol, payload, allow_clear=True)

    def test_blocked_request_never_reaches_the_bus(self):
        bus = open_sim()
        sent = []
        real_send = bus._send
        bus._send = lambda f: (sent.append(f), real_send(f))
        client = DiagClient(bus, self._abs())
        client.protocol = "uds"
        for payload in (b"\x27\x01", b"\x2E\xF1\x90\x00", b"\x31\x01\xFF\x00", b"\x11\x01",
                        b"\x34\x00", b"\x36\x01", b"\x10\x02", b"\x14\xFF\xFF\xFF"):
            with self.assertRaises(BlockedServiceError):
                client._request(payload)
        self.assertEqual(sent, [])
        with self.assertRaises(BlockedServiceError):
            client.clear_dtcs(confirmed=False)
        self.assertEqual(sent, [])
        bus.close()

    @staticmethod
    def _abs():
        return next(m for m in load_brand("toyota").modules if m.key == "abs")


# ---------------------------------------------------------------- brand data
def minimal_brand():
    return {
        "key": "test", "name": {"en": "Test", "ar": "تجربة"},
        "bus": {"bitrate": 500000, "id_bits": 11, "source": "x", "verified": False},
        "modules": [
            {"key": "abs", "role": "abs", "name": {"en": "ABS", "ar": "المكابح"},
             "request_id": "7B0", "response_id": "7B8", "protocol": "auto",
             "source": "community list", "verified": False},
            {"key": "body", "role": "body", "name": {"en": "Body", "ar": "الهيكل"},
             "request_id": "750", "response_id": "758", "ext_address": "40",
             "source": "community list", "verified": False},
        ],
        "data_ids": [
            {"key": "vin", "service": "22", "id": "F190", "format": "ascii",
             "name": {"en": "VIN", "ar": "رقم الهيكل"}, "source": "ISO 14229-1", "verified": False},
        ],
    }


class BrandDataTests(unittest.TestCase):
    def test_minimal_brand_parses(self):
        b = parse_brand(minimal_brand())
        body = b.modules[1]
        self.assertEqual((body.request_id, body.response_id, body.tx_ext, body.rx_ext),
                         (0x750, 0x758, 0x40, 0x40))
        self.assertEqual(body.address_text, "750/758 ext 40")
        self.assertEqual(b.modules[0].address_text, "7B0/7B8")
        self.assertNotEqual(b.modules[0].uid, body.uid)
        self.assertIs(b.module_by_uid(body.uid), body)
        self.assertEqual(b.data_ids[0].request(), b"\x22\xF1\x90")
        self.assertEqual(b.name("ar"), "تجربة")

    def broken(self, change):
        data = copy.deepcopy(minimal_brand())
        change(data)
        with self.assertRaises(BrandDataError):
            parse_brand(data)

    def test_every_entry_needs_source_and_verified(self):
        self.broken(lambda d: d["modules"][0].pop("source"))
        self.broken(lambda d: d["modules"][0].update(source="  "))
        self.broken(lambda d: d["modules"][0].pop("verified"))
        self.broken(lambda d: d["modules"][0].update(verified="no"))
        self.broken(lambda d: d["data_ids"][0].pop("source"))
        self.broken(lambda d: d["data_ids"][0].pop("verified"))
        self.broken(lambda d: d["bus"].pop("source"))

    def test_bad_entries_are_refused(self):
        self.broken(lambda d: d["modules"][0].update(request_id="7XZ"))
        self.broken(lambda d: d["modules"][0].update(name={"en": "ABS"}))          # no Arabic
        self.broken(lambda d: d["modules"][0].update(role="radio"))
        self.broken(lambda d: d["modules"][0].update(protocol="kline"))
        self.broken(lambda d: d["modules"].append(dict(d["modules"][0])))         # duplicate key
        self.broken(lambda d: d["modules"][1].update(ext_address=None,             # same reply
                                                     request_id="7B0", response_id="7B8"))
        self.broken(lambda d: d["data_ids"][0].update(service="2E"))              # write service
        self.broken(lambda d: d["data_ids"][0].update(service="1A", id="F190"))   # id too big
        self.broken(lambda d: d["data_ids"][0].update(modules=["radio"]))
        self.broken(lambda d: d["bus"].update(id_bits=12))
        self.broken(lambda d: d.update(modules=[]))

    def test_toyota_file(self):
        self.assertIn("toyota", list_brands())
        b = load_brand("toyota")
        self.assertFalse(b.extended_ids)
        self.assertEqual(b.bitrate, 500_000)
        roles = {m.role for m in b.modules}
        self.assertTrue({"engine", "transmission", "abs", "airbag", "body", "cluster"} <= roles)
        for m in b.modules:
            self.assertTrue(m.source)
            self.assertTrue(m.name("en") and m.name("ar"))
        for d in b.data_ids:
            self.assertTrue(d.source)
        # 'verified' = confirmed on a real car with this program: nothing yet,
        # not even the engine (its address is standard, the module scan is not)
        self.assertEqual([m.key for m in b.modules if m.verified], [])
        self.assertFalse(any(d.verified for d in b.data_ids))
        body = next(m for m in b.modules if m.key == "body")
        self.assertEqual(body.tx_ext, 0x40)

    def test_missing_brand_file(self):
        with self.assertRaises(BrandDataError):
            load_brand("no_such_brand")


# ---------------------------------------------------------------- parsing
class ParsingTests(unittest.TestCase):
    def test_uds_status_bits(self):
        self.assertEqual(uds_kind(0x08), "Stored")
        self.assertEqual(uds_kind(0x2F), "Stored")
        self.assertEqual(uds_kind(0x04), "Pending")
        self.assertEqual(uds_kind(0x20), "History")
        self.assertIsNone(uds_kind(0x00))

    def test_kwp_status_bits(self):
        self.assertEqual(kwp_kind(0x60), "Stored")
        self.assertEqual(kwp_kind(0xE1), "Stored")
        self.assertEqual(kwp_kind(0x40), "Pending")
        self.assertEqual(kwp_kind(0x20), "History")

    def test_uds_reply(self):
        reply = (b"\x59\x02\xFF" + dtc_bytes("C1241") + b"\x00\x09"
                 + dtc_bytes("C0200") + b"\x1C\x04"
                 + dtc_bytes("U0100") + b"\x00\x20"
                 + dtc_bytes("B1000") + b"\x00\x00"       # status 0: not reported
                 + b"\x00\x00\x00\x08")                    # empty code: skipped
        self.assertEqual(parse_uds_dtcs(reply), [("C1241", "Stored"), ("C0200-1C", "Pending"),
                                                 ("U0100", "History")])
        # testFailed (bit 0) = failing at the time of the test: "Active"
        self.assertEqual(parse_uds_dtc_status(reply), [
            ("C1241", "Stored", True), ("C0200-1C", "Pending", False),
            ("U0100", "History", False)])
        self.assertEqual(parse_uds_dtcs(b"\x59\x02\xFF"), [])
        with self.assertRaises(DiagError) as caught:
            parse_uds_dtcs(b"\x58\x00")
        self.assertEqual(caught.exception.key, "module_bad_reply")

    def test_kwp_reply(self):
        reply = (b"\x58\x03" + dtc_bytes("B0100") + b"\x60" + dtc_bytes("B0103") + b"\x40"
                 + dtc_bytes("B1650") + b"\x20")
        self.assertEqual(parse_kwp_dtcs(reply), [("B0100", "Stored"), ("B0103", "Pending"),
                                                 ("B1650", "History")])
        self.assertEqual(parse_kwp_dtcs(b"\x58\x00"), [])
        with self.assertRaises(DiagError):
            parse_kwp_dtcs(b"\x59\x02\xFF")

    def test_decode_value(self):
        self.assertEqual(decode_value(b"89540-SIM02\x00\x00", "ascii"), "89540-SIM02")
        self.assertEqual(decode_value(b"\x01\xAB", "ascii"), "01 AB")       # nothing printable
        self.assertEqual(decode_value(b"\x01\xAB", "hex"), "01 AB")

    def test_failure_type_suffix_keeps_description(self):
        self.assertEqual(dtc_mod.lookup("P0301-1C"), dtc_mod.lookup("P0301"))


# ---------------------------------------------------------------- ISO-TP extended addressing
class ScriptedBus(CanBus):
    """Records sent frames; 'handler(frame)' returns reply frame data (8 bytes each)."""

    def __init__(self, handler, reply_id=0x758):
        super().__init__()
        self.handler, self.reply_id = handler, reply_id
        self.sent: list[CanFrame] = []
        self.rx: deque[CanFrame] = deque()

    def _open(self, bitrate, extended, filters):
        pass

    def _close(self):
        pass

    def _send(self, frame):
        self.sent.append(frame)
        for data in self.handler(frame) or []:
            self.rx.append(CanFrame(self.reply_id, bytes(data).ljust(8, b"\x00"), False))

    def _recv(self, timeout):
        return self.rx.popleft() if self.rx else None


class ExtendedAddressingTests(unittest.TestCase):
    def test_single_frame_and_multi_frame_reply_on_simulator(self):
        bus = open_sim()
        bus.add_rx_filters([RxFilter(0x758, 0x7FF)])
        sent = []
        real_send = bus._send
        bus._send = lambda f: (sent.append(bytes(f.data)), real_send(f))
        iso = IsoTp(bus, physical(0x750, 0x758, tx_ext=0x40))
        replies = iso.request(b"\x22\xF1\x90", ecu_id=0x758, timeout=0.5)
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0].data[:3], b"\x62\xF1\x90")
        self.assertEqual(replies[0].data[3:].decode(), bus.body.diag.ids[0xF190].decode())
        self.assertEqual(sent[0][:5], b"\x40\x03\x22\xF1\x90")       # address byte first
        self.assertEqual(sent[1][:2], b"\x40\x30")                   # flow control too
        # a different address byte reaches nobody
        other = IsoTp(bus, physical(0x750, 0x758, tx_ext=0x41))
        self.assertEqual(other.request(b"\x22\xF1\x90", ecu_id=0x758, timeout=0.2), [])
        bus.close()

    def test_multi_frame_request_carries_the_address_byte(self):
        def handler(frame):
            if frame.data[1] >> 4 == 1:                  # first frame -> flow control
                return [b"\x40\x30\x00\x00"]
            if frame.data[1] >> 4 == 2 and frame.data[1] & 0x0F == 2:
                return [b"\x40\x02\x62\xF1"]
            return []

        bus = ScriptedBus(handler)
        bus.open(500_000, False, [])
        iso = IsoTp(bus, physical(0x750, 0x758, tx_ext=0x40))
        payload = bytes(range(0x10, 0x10 + 14))        # 14 bytes: FF(5) + CF(6) + CF(3)
        replies = iso.request(payload, ecu_id=0x758, timeout=0.3)
        frames = [bytes(f.data) for f in bus.sent]
        self.assertEqual(frames[0][:3], b"\x40\x10\x0E")
        self.assertEqual(frames[0][3:], payload[:5])
        self.assertEqual(frames[1][:2], b"\x40\x21")
        self.assertEqual(frames[1][2:], payload[5:11])
        self.assertEqual(frames[2][:2], b"\x40\x22")
        self.assertEqual(frames[2][2:5], payload[11:])
        self.assertTrue(all(len(f) == 8 for f in frames))
        self.assertEqual(replies[0].data, b"\x62\xF1")

    def test_reply_with_wrong_address_byte_is_ignored(self):
        bus = ScriptedBus(lambda f: [b"\x41\x03\x62\xF1\x90", b"\x40\x03\x62\xF1\x91"])
        bus.open(500_000, False, [])
        iso = IsoTp(bus, physical(0x750, 0x758, tx_ext=0x40))
        replies = iso.request(b"\x22\xF1\x90", ecu_id=0x758, timeout=0.2)
        self.assertEqual([r.data for r in replies], [b"\x62\xF1\x91"])

    def test_normal_addressing_unchanged(self):
        bus = ScriptedBus(lambda f: [b"\x02\x50\x01"], reply_id=0x7B8)
        bus.open(500_000, False, [])
        iso = IsoTp(bus, physical(0x7B0, 0x7B8))
        self.assertEqual(iso.request(b"\x10\x01", ecu_id=0x7B8, timeout=0.2)[0].data, b"\x50\x01")
        self.assertEqual(bytes(bus.sent[0].data), b"\x02\x10\x01\x00\x00\x00\x00\x00")


# ---------------------------------------------------------------- scan on the simulator
class SimulatorScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.brand = load_brand("toyota")
        cls.bus = open_sim()
        cls.progress = []
        cls.results = scan_modules(cls.bus, cls.brand,
                                   progress=lambda i, n, m: cls.progress.append((i, n, m.key)))
        cls.by_key = {r.module.key: r for r in cls.results}

    @classmethod
    def tearDownClass(cls):
        cls.bus.close()

    def test_statuses_and_protocols(self):
        got = {k: (r.status, r.protocol) for k, r in self.by_key.items()}
        self.assertEqual(got, {
            "engine": (OK, "kwp"), "transmission": (OK, "uds"), "abs": (OK, "uds"),
            "airbag": (OK, "kwp"), "body": (OK, "uds"), "cluster": (NO_ANSWER, None)})
        self.assertFalse(self.by_key["cluster"].answered)
        self.assertEqual([p[0] for p in self.progress], list(range(len(self.brand.modules))))

    def test_codes(self):
        codes = {k: sorted((d.code, d.kind) for d in r.dtcs) for k, r in self.by_key.items()}
        self.assertEqual(codes["abs"], [("C0200-1C", "Pending"), ("C1241", "Stored"),
                                        ("U0100", "History")])
        self.assertEqual(codes["airbag"], [("B0100", "Stored"), ("B0103", "Pending"),
                                           ("B1650", "History")])
        self.assertEqual(codes["body"], [("B2799", "Stored")])
        self.assertEqual(codes["engine"], [("P0171", "Stored"), ("P0301", "Stored"),
                                           ("P0420", "Pending")])
        self.assertEqual(codes["cluster"], [])
        for r in self.results:
            for d in r.dtcs:
                self.assertEqual(d.ecu_id, r.module.uid)
                self.assertIn(d.kind, MODULE_KINDS)

    def test_identification(self):
        ident = {k: {d.key: v for d, v in r.ident} for k, r in self.by_key.items()}
        self.assertEqual(ident["abs"]["part_number"], "89540-SIM02")
        self.assertEqual(ident["abs"]["vin"], self.bus.abs.diag.ids[0xF190].decode())
        self.assertEqual(ident["body"]["software_version"], "BODY 5.0")
        self.assertIn("vin_kwp", ident["airbag"])           # KWP 1A 90
        self.assertNotIn("vin", ident["airbag"])            # UDS ids not sent to KWP modules

    def test_stop_marks_the_rest_not_scanned(self):
        from threading import Event
        stop = Event()
        stop.set()
        bus = open_sim()
        results = scan_modules(bus, self.brand, cancel_event=stop)
        self.assertEqual({r.status for r in results}, {NOT_SCANNED})
        bus.close()

    def test_wrong_bus_is_refused(self):
        bus = SimulatedCanBus()
        with self.assertRaises(DiagError) as caught:
            check_bus(bus, self.brand)                  # not open
        self.assertEqual(caught.exception.key, "not_connected")
        bus.open(250_000, False, [])
        with self.assertRaises(DiagError) as caught:
            scan_modules(bus, self.brand)
        self.assertEqual(caught.exception.key, "scan_wrong_bus")
        bus.close()
        bus.open(500_000, True, [])                     # 29-bit car: not supported yet
        with self.assertRaises(DiagError):
            scan_modules(bus, self.brand)
        bus.close()


class ModuleClearTests(unittest.TestCase):
    def setUp(self):
        self.brand = load_brand("toyota")
        self.bus = open_sim()
        self.results = {r.module.key: r for r in scan_modules(self.bus, self.brand)}

    def tearDown(self):
        self.bus.close()

    def test_clear_needs_confirmation(self):
        with self.assertRaises(BlockedServiceError):
            clear_module(self.bus, self.results["abs"], confirmed=False)
        self.assertEqual(len(self.bus.abs_codes), 3)

    def test_clear_one_uds_module_only(self):
        self.assertEqual(clear_module(self.bus, self.results["abs"], confirmed=True), "OK")
        self.assertEqual(self.bus.abs_codes, [])
        self.assertEqual(len(self.bus.airbag_codes), 3)
        self.assertEqual(self.bus.engine.stored, ["P0301", "P0171"])

    def test_clear_kwp_module(self):
        self.assertEqual(clear_module(self.bus, self.results["airbag"], confirmed=True), "OK")
        self.assertEqual(self.bus.airbag_codes, [])
        self.assertEqual(len(self.bus.abs_codes), 3)

    def test_module_that_never_answered_cannot_be_cleared(self):
        with self.assertRaises(DiagError):
            clear_module(self.bus, self.results["cluster"], confirmed=True)


# ---------------------------------------------------------------- J2534 extra filters
class J2534FilterTests(unittest.TestCase):
    @patch("cardiag.transport.j2534_bus.J2534Device")
    def test_only_uncovered_filters_are_added(self, device_type):
        device = device_type.return_value
        device.read_version.return_value = {"api": "04.04"}
        channel = Mock()
        device.connect.return_value = channel
        bus = J2534CanBus("mock-j2534.dll", "Mock device")
        bus.open(500_000, False, [RxFilter(0x7E8, 0x7F8)])
        self.assertEqual(channel.start_filter.call_count, 1)
        bus.add_rx_filters([RxFilter(0x7E9, 0x7FF),          # covered by 7E8/7F8
                            RxFilter(0x7B8, 0x7FF), RxFilter(0x7B8, 0x7FF),
                            RxFilter(0x788, 0x7FF)])
        self.assertEqual(channel.start_filter.call_count, 3)
        bus.shutdown()

    def test_adding_filters_needs_an_open_bus(self):
        with self.assertRaises(Exception):
            SimulatedCanBus().add_rx_filters([RxFilter(0x7B8, 0x7FF)])


# ---------------------------------------------------------------- window text and report
def fake_results():
    brand = load_brand("toyota")
    mods = {m.key: m for m in brand.modules}
    abs_ = mods["abs"]
    # a verified module, to check how verified modules are shown
    mods["engine"] = dataclasses.replace(mods["engine"], verified=True)
    return brand, [
        ModuleResult(mods["engine"], OK, "kwp",
                     [Dtc("P0301", "Stored", mods["engine"].uid, "engine")]),
        ModuleResult(abs_, OK, "uds", [Dtc("C1241", "Stored", abs_.uid, "abs"),
                                       Dtc("C0200-1C", "Pending", abs_.uid, "abs"),
                                       Dtc("U0100", "History", abs_.uid, "abs")]),
        ModuleResult(mods["airbag"], ERROR, "kwp", error_key="module_codes_refused"),
        ModuleResult(mods["body"], OK, "uds"),
        ModuleResult(mods["cluster"], NO_ANSWER),
        ModuleResult(mods["transmission"], NOT_SCANNED),
    ]


class ModulePresentationTests(unittest.TestCase):
    def test_rows_and_labels(self):
        brand, results = fake_results()
        for lang in ("en", "ar"):
            tr = Translator(lang)
            rows = [module_row(r, tr) for r in results]
            self.assertEqual(rows[0][1:], ("7E0/7E8", tr("modules.protocol.kwp"),
                                           tr("modules.status.ok"), "1", tr("modules.verified")))
            self.assertEqual(rows[1][4:], ("3", tr("modules.unverified")))
            self.assertIn(tr("errors.module_codes_refused"), rows[2][3])
            self.assertEqual(rows[4][2:5], ("-", tr("modules.status.no_answer"), "-"))
            self.assertEqual(rows[5][3], tr("modules.status.not_scanned"))
            self.assertEqual(rows[3][1], "750/758 ext 40")
            self.assertTrue(module_display_label(results[1].module, tr).endswith(
                tr("modules.unverified_tag")))
            self.assertNotIn(tr("modules.unverified_tag"),
                             module_display_label(results[0].module, tr))
            self.assertEqual(module_summary(results, tr),
                             tr("modules.summary", found=4, total=6, codes=4))

    def test_unknown_error_key_falls_back(self):
        _, results = fake_results()
        r = ModuleResult(results[0].module, ERROR, "uds", error_key="nonsense")
        tr = Translator("en")
        self.assertIn(tr("errors.module_error"), module_status_text(r, tr))


class ModuleClearWarningTests(unittest.TestCase):
    def setUp(self):
        self.mods = {m.key: m for m in load_brand("toyota").modules}

    def test_airbag_gets_safety_warning_in_both_languages(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            body = module_clear_body(self.mods["airbag"], tr)
            self.assertIn(("warning", tr("clear.airbag_warning")), body)
            self.assertEqual(body[1], ("warning", tr("clear.airbag_warning")))  # right below intro
            for key in ("abs", "engine", "body", "transmission"):
                texts = [t for _, t in module_clear_body(self.mods[key], tr)]
                self.assertNotIn(tr("clear.airbag_warning"), texts)
        self.assertIn("may NOT open", Translator("en")("clear.airbag_warning"))

    def test_engine_items_only_for_engine(self):
        tr = Translator("en")
        engine = [t for _, t in module_clear_body(self.mods["engine"], tr)]
        airbag = [t for _, t in module_clear_body(self.mods["airbag"], tr)]
        for key in ("clear.erased_readiness", "clear.stays_permanent"):
            self.assertIn(tr(key), engine)
            self.assertNotIn(tr(key), airbag)

    def reread(self, key, status=OK, codes=()):
        m = self.mods[key]
        return ModuleResult(m, status, "kwp" if status in (OK, ERROR) else None,
                            [Dtc(c, "Stored", m.uid, key) for c in codes])

    def test_airbag_refusal_is_explained(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            note = ("warning", tr("clear.airbag_refused"))
            for outcome in ("NRC:22", "NRC:31"):
                body = module_clear_result_body(self.mods["airbag"], outcome,
                                                self.reread("airbag", codes=["B0100"]), "x", tr)
                self.assertEqual(body, [("normal", "x"), note])
            self.assertEqual(module_clear_result_body(self.mods["abs"], "NRC:22",
                                                      self.reread("abs"), "x", tr),
                             [("normal", "x")])

    def test_airbag_no_answer_is_not_a_refusal(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            for fresh in (self.reread("airbag", codes=["B0100"]), None):
                body = module_clear_result_body(self.mods["airbag"], "NO_ANSWER", fresh, "x", tr)
                self.assertEqual(body, [("normal", "x"), ("warning", tr("clear.airbag_no_answer"))])
                self.assertNotIn(tr("clear.airbag_refused"), [t for _, t in body])
        en = Translator("en")("clear.airbag_no_answer")
        self.assertIn("did not answer", en)
        self.assertNotIn("crash", en)
        self.assertNotIn("refuse", en)

    def test_airbag_ok_but_codes_still_there(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            body = module_clear_result_body(self.mods["airbag"], "OK",
                                            self.reread("airbag", codes=["B0100", "B1650"]),
                                            "x", tr)
            self.assertEqual(body, [("normal", "x"),
                                    ("warning", tr("clear.airbag_codes_remain", count=2))])
            self.assertIn("2", body[1][1])
        # other modules: no airbag text
        self.assertEqual(module_clear_result_body(self.mods["abs"], "OK",
                                                  self.reread("abs", codes=["C1241"]), "x",
                                                  Translator("en")), [("normal", "x")])

    def test_airbag_ok_but_no_answer_when_read_again(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            note = ("warning", tr("clear.airbag_no_reread"))
            for fresh in (self.reread("airbag", status=NO_ANSWER), None):
                self.assertEqual(module_clear_result_body(self.mods["airbag"], "OK", fresh, "x",
                                                          tr), [("normal", "x"), note])

    def test_airbag_really_cleared_needs_no_note(self):
        tr = Translator("en")
        self.assertEqual(module_clear_result_body(self.mods["airbag"], "OK",
                                                  self.reread("airbag"), "x", tr),
                         [("normal", "x")])

    def test_airbag_ok_but_codes_remain_on_simulator(self):
        """End to end: the module says OK but the fault is still present."""
        brand = load_brand("toyota")
        bus = open_sim()
        try:
            result = next(r for r in scan_modules(bus, brand) if r.module.key == "airbag")
            bus.airbag.diag.clear = lambda: None          # accepts, but nothing is erased
            outcome = clear_module(bus, result, confirmed=True)
            fresh = scan_module(bus, result.module, brand.data_ids)
        finally:
            bus.close()
        self.assertEqual(outcome, "OK")
        self.assertEqual(len(fresh.dtcs), 3)
        tr = Translator("en")
        self.assertIn(("warning", tr("clear.airbag_codes_remain", count=3)),
                      module_clear_result_body(result.module, outcome, fresh, "x", tr))


class ModuleReportTests(unittest.TestCase):
    """Module results in the report: one DTC group per module with codes, and
    the systems table built from the same summary as the Vehicle tab."""

    def report(self, lang="en", results=None):
        from cardiag.quickscan import build_summary
        brand, fake = fake_results()
        results = fake if results is None else results
        tr = Translator(lang)
        summary = build_summary({}, None, None, results, brand, tr)
        snap = SessionSnapshot(brand_name="Toyota", summary=summary, modules=results)
        return brand, summary, build_report(snap, tr, False, now=NOW)

    def test_report_model(self):
        brand, summary, r = self.report()
        systems = [s for s in r.systems if s.kind == "system"]
        self.assertEqual(len(systems), 6)
        self.assertEqual([g.system for g in r.dtc_groups],
                         [x.module.name("en") for x in fake_results()[1][:2]])
        abs_rows = r.dtc_groups[1].rows
        self.assertEqual([x.code for x in abs_rows], ["C1241", "C0200-1C", "U0100"])
        self.assertEqual([x.status for x in abs_rows], ["Stored", "Pending", "History"])
        self.assertEqual(r.code_count, summary.total())

    def test_no_module_codes(self):
        brand, results = fake_results()
        empty = [ModuleResult(x.module, x.status, x.protocol) for x in results]
        _, _, r = self.report(results=empty)
        self.assertEqual(r.dtc_groups, [])
        self.assertEqual(r.dtc_note, Translator("en")("report.no_codes"))

    def test_pdf_has_all_module_codes_in_both_languages(self):
        brand, results = fake_results()
        with tempfile.TemporaryDirectory() as tmp:
            for lang in ("en", "ar"):
                tr = Translator(lang)
                _, _, r = self.report(lang)
                drawn = " ".join(write_pdf(r, os.path.join(tmp, f"m_{lang}.pdf")))
                for code in ("P0301", "C1241", "C0200-1C", "U0100"):
                    self.assertIn(code, drawn)
                for text in (brand.modules[2].name(lang), "750/758 ext 40",
                             tr("summary.result.no_answer"), tr("report.status.History"),
                             tr("report.dtc_group", system=results[1].module.name(lang),
                                count=3)):
                    self.assertIn(text, drawn)


class ModuleTranslationTests(unittest.TestCase):
    def test_dynamic_keys_exist(self):
        keys = [f"kind.{k}" for k in MODULE_KINDS]
        keys += [f"modules.group_title.{k}" for k in MODULE_KINDS]
        keys += [f"modules.group_help.{k}" for k in MODULE_KINDS]
        keys += [f"modules.status.{s}" for s in (OK, NO_ANSWER, ERROR, NOT_SCANNED)]
        keys += [f"modules.protocol.{p}" for p in services.PROTOCOLS]
        keys += [f"errors.{k}" for k in ("module_error", "module_unknown_protocol",
                                         "module_no_codes_reply", "module_codes_refused",
                                         "module_bad_reply", "scan_wrong_bus",
                                         BlockedServiceError.key, BrandDataError.key)]
        for lang in ("en", "ar"):
            tr = Translator(lang)
            for key in keys:
                self.assertTrue(tr.has(key), f"{lang}: missing {key}")


if __name__ == "__main__":
    unittest.main()
