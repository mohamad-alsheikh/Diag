"""One list of control units: OBD2 and the module scan merged.

The engine ECU answers OBD2 (reply 7E8) and the Toyota module scan (7E0/7E8):
it must be ONE row with its codes merged and no code twice. The Topology,
the List, Quick Erase and the report all use these rows, so their counts
match. Also the header icons' rules (battery colours, hover texts) and the
internet check, which must never block.
"""

import threading
import time
import unittest
from datetime import datetime
from unittest.mock import patch

from cardiag import quickscan as qs
from cardiag import topology as topo
from cardiag.diag import ERROR, NO_ANSWER, OK, ModuleResult, load_brand
from cardiag.erase import plan_quick_erase
from cardiag.i18n import Translator
from cardiag.netcheck import MIN_INTERVAL, InternetChecker, is_online
from cardiag.obd import Dtc, ObdClient
from cardiag.presentation import (BATTERY_BAD, BATTERY_LOW, BATTERY_OK, battery_level,
                                  battery_text, header_tips, quick_erase_body,
                                  unit_code_groups)
from cardiag.report.model import SessionSnapshot, build_report
from cardiag.sim import SimulatedCanBus


def identify(obd):
    from cardiag.gui.app import App
    return App._collect_info(obd)


class SimulatorMergeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bus = SimulatedCanBus()
        try:
            obd = ObdClient(bus)
            obd.connect()
            cls.toyota = load_brand("toyota")
            cls.result = qs.run_quick_scan(obd, bus, cls.toyota, identify)
        finally:
            bus.shutdown()

    def summary(self, lang="en"):
        r = self.result
        return qs.build_summary(r.info, r.dtcs, r.obd_error_key, r.modules, self.toyota,
                                Translator(lang))

    def module(self, role):
        return next(m for m in self.toyota.modules if m.role == role)

    def test_engine_and_transmission_are_one_row_each(self):
        summary = self.summary()
        keys = [r.key for r in summary.rows]
        self.assertEqual(len(keys), len(set(keys)))
        for role, ecu in (("engine", 0x7E8), ("transmission", 0x7E9)):
            m = self.module(role)
            rows = [r for r in summary.rows if r.obd_ecu == ecu or r.module_uid == m.uid]
            self.assertEqual(len(rows), 1, role)
            row = rows[0]
            self.assertEqual((row.obd_ecu, row.module_uid), (ecu, m.uid))
            self.assertEqual(row.name, m.name("en"))
            self.assertEqual(row.address, m.address_text)
        self.assertNotIn("obd:7E8", keys)
        self.assertNotIn("obd:7E9", keys)
        # every brand module is listed once, and nothing else is added
        self.assertEqual(len(summary.rows), len(self.toyota.modules))

    def test_codes_are_merged_without_duplicates(self):
        summary = self.summary()
        engine = next(r for r in summary.rows if r.module_uid == self.module("engine").uid)
        pairs = [(d.code, d.kind) for d in engine.codes]
        self.assertEqual(len(pairs), len(set(pairs)))
        obd = {(d.code, d.kind) for d in self.result.dtcs if d.ecu_id == 0x7E8}
        mod = {(d.code, d.kind) for r in self.result.modules if r.module.role == "engine"
               for d in r.dtcs}
        self.assertTrue(obd & mod)                    # the simulator reports some twice
        self.assertEqual(set(pairs), obd | mod)       # ... but they are listed once
        self.assertEqual(engine.count, len(obd | mod))
        self.assertLess(engine.count, len(obd) + len(mod))
        self.assertEqual(engine.obd_count, len(obd))
        self.assertEqual(engine.module_count, len(mod))

    def test_list_topology_and_report_counts_match(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            summary = self.summary(lang)
            self.assertEqual(summary.total(), sum(r.count or 0 for r in summary.rows))
            lay = topo.layout(summary, 900, tr.rtl)
            self.assertEqual([n.key for n in lay.nodes], [r.key for r in summary.rows])
            self.assertEqual([n.count for n in lay.nodes], [r.count for r in summary.rows])
            snap = SessionSnapshot(brand_name="Toyota", summary=summary, dtcs=self.result.dtcs,
                                   modules=self.result.modules, test_time=datetime(2026, 1, 5))
            report = build_report(snap, tr, False, now=datetime(2026, 1, 5))
            self.assertEqual(report.system_count, len(summary.rows))
            self.assertEqual(report.code_count, summary.total())
            self.assertEqual([s.name for s in report.systems], [r.name for r in summary.rows])
            faults = [r for r in summary.rows if r.result == qs.SYS_FAULTS]
            self.assertEqual([g.system for g in report.dtc_groups], [r.name for r in faults])
            for g, r in zip(report.dtc_groups, faults):
                self.assertEqual(len(g.rows), r.count, r.name)
                shown = sum(len(m.codes) for k in unit_code_groups(r, tr) for m in k.modules)
                self.assertEqual(shown, r.count, r.name)

    def test_quick_erase_lists_a_merged_unit_once_and_uses_both_clears(self):
        summary = self.summary()
        plan = plan_quick_erase(summary, self.result.modules)
        engine = self.module("engine")
        self.assertEqual(plan.systems.count(engine.name("en")), 1)
        self.assertIn(engine.name("en"), plan.obd_systems)            # OBD2 Mode 04
        self.assertIn(engine.uid, {r.module.uid for r in plan.modules})   # module clear
        self.assertEqual(plan.system_count, len(plan.systems))
        self.assertEqual(sum(plan.counts.values()), summary.total())
        tr = Translator("en")
        items = [t for kind, t in quick_erase_body(plan, tr) if kind == "item"]
        line = tr("erase.item", system=engine.name("en"), count=plan.counts[engine.name("en")])
        self.assertEqual(items.count(line), 1)


class MergeRuleTests(unittest.TestCase):
    """build_summary with hand-made results, to pin the rules."""

    def setUp(self):
        self.tr = Translator("en")
        self.toyota = load_brand("toyota")
        self.engine = next(m for m in self.toyota.modules if m.role == "engine")
        self.body = next(m for m in self.toyota.modules if m.rx_ext is not None)

    def results(self, engine):
        return [engine if m is self.engine else ModuleResult(m, NO_ANSWER)
                for m in self.toyota.modules]

    def build(self, dtcs, engine, ecus=((0x7E8, "ECM", "engine", 0),)):
        return qs.build_summary({"ecus": list(ecus)}, dtcs, None, self.results(engine),
                                self.toyota, self.tr)

    def engine_row(self, summary):
        return next(r for r in summary.rows if r.module_uid == self.engine.uid)

    def test_same_code_from_both_is_one_code(self):
        obd = [Dtc("P0301", "Stored", 0x7E8), Dtc("P0301", "Stored", 0x7E8)]
        mod = ModuleResult(self.engine, OK, "uds", dtcs=[
            Dtc("P0301", "Stored", self.engine.uid, active=True),
            Dtc("P0171", "History", self.engine.uid)])
        row = self.engine_row(self.build(obd, mod))
        self.assertEqual([(d.code, d.kind) for d in row.codes],
                         [("P0301", "Stored"), ("P0171", "History")])
        self.assertTrue(row.codes[0].active)          # active if either said so
        self.assertEqual((row.result, row.count), (qs.SYS_FAULTS, 2))

    def test_result_when_the_two_parts_differ(self):
        # OBD2 has codes, the module could not be read: the codes still show
        mod = ModuleResult(self.engine, ERROR)
        row = self.engine_row(self.build([Dtc("P0420", "Pending", 0x7E8)], mod))
        self.assertEqual((row.result, row.count), (qs.SYS_FAULTS, 1))
        # OBD2 clean, the module did not answer: the unit answered, no codes
        mod = ModuleResult(self.engine, NO_ANSWER)
        row = self.engine_row(self.build([], mod))
        self.assertEqual((row.result, row.count), (qs.SYS_OK, 0))
        self.assertTrue(row.answered)
        # OBD2 clean, the module refused its codes: we can't say it is clean
        mod = ModuleResult(self.engine, ERROR)
        row = self.engine_row(self.build([], mod))
        self.assertEqual(row.result, qs.SYS_ERROR)

    def test_obd_unit_without_a_module_stays_its_own_row(self):
        summary = self.build([Dtc("P0500", "Stored", 0x7EA)], ModuleResult(self.engine, OK, "uds"),
                             ecus=[(0x7E8, "ECM", "engine", 0), (0x7EA, None, None, 0)])
        extra = [r for r in summary.rows if r.obd_ecu == 0x7EA]
        self.assertEqual(len(extra), 1)
        self.assertEqual((extra[0].key, extra[0].module_uid, extra[0].count), ("obd:7EA", None, 1))

    def test_extended_address_module_never_merges_with_obd(self):
        ecu = self.body.response_id
        summary = self.build([], ModuleResult(self.engine, OK, "uds"),
                             ecus=[(0x7E8, "ECM", "engine", 0), (ecu, None, None, 0)])
        self.assertIsNone(next(r for r in summary.rows if r.module_uid == self.body.uid).obd_ecu)
        self.assertTrue(any(r.key == f"obd:{ecu:X}" for r in summary.rows))

    def test_generic_mode_has_only_obd_rows(self):
        summary = qs.build_summary({"ecus": [(0x7E8, "ECM", "engine", 0)]},
                                   [Dtc("P0301", "Stored", 0x7E8)], None, None, None, self.tr)
        self.assertEqual([(r.key, r.count) for r in summary.rows], [("obd:7E8", 1)])


class BatteryLevelTests(unittest.TestCase):
    def test_thresholds(self):
        for volts, level in ((14.2, BATTERY_OK), (12.01, BATTERY_OK), (12.0, BATTERY_LOW),
                             (11.8, BATTERY_LOW), (11.5, BATTERY_LOW), (11.49, BATTERY_BAD),
                             (0.0, BATTERY_BAD), (None, BATTERY_BAD), ("x", BATTERY_BAD)):
            self.assertEqual(battery_level(volts), level, volts)

    def test_hover_texts_in_both_languages(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            tips = header_tips(tr, 12.4, "TOPDON RLink", True)
            self.assertIn("12.40", tips["battery"])
            self.assertEqual(tips["vci"], tr("header.vci_on", name="TOPDON RLink"))
            self.assertEqual(tips["internet"], tr("header.net_on"))
            tips = header_tips(tr, None, None, None)
            self.assertEqual(tips["battery"], tr("header.battery_none"))
            self.assertEqual(tips["vci"], tr("header.vci_off"))
            self.assertEqual(tips["internet"], tr("header.net_checking"))
            low = header_tips(tr, 11.0, None, False)
            self.assertEqual(low["internet"], tr("header.net_off"))
            self.assertEqual(low["battery"], tr("header.battery_bad",
                                                value=battery_text(11.0, tr)))


class InternetCheckTests(unittest.TestCase):
    def test_a_connection_is_opened_and_nothing_is_sent(self):
        calls = []

        class FakeSocket:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def sendall(self, data):
                raise AssertionError("must not send data")

            send = sendall

        def connect(address, timeout):
            calls.append((address, timeout))
            return FakeSocket()
        self.assertTrue(is_online("example.test", 80, 2.0, connect=connect))
        self.assertEqual(calls, [(("example.test", 80), 2.0)])

        def fail(address, timeout):
            raise OSError("no network")
        self.assertFalse(is_online(connect=fail))

    def test_never_blocks_and_not_more_often_than_30_s(self):
        release = threading.Event()
        results = []

        def slow():
            release.wait(5)          # a hanging network must not hold up the caller
            return True
        checker = InternetChecker(results.append, interval=1, check=slow)
        self.assertEqual(checker.interval, MIN_INTERVAL)
        t0 = time.monotonic()
        checker.start()
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertTrue(checker.running)
        self.assertEqual(results, [])
        release.set()
        end = time.monotonic() + 5
        while not results and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(results, [True])
        time.sleep(0.2)
        self.assertEqual(results, [True])            # no second check within 30 s
        checker.stop()
        checker._thread.join(2)
        self.assertFalse(checker.running)

    def test_a_failing_check_counts_as_offline(self):
        results = []
        checker = InternetChecker(results.append,
                                  check=lambda: (_ for _ in ()).throw(RuntimeError("x")))
        checker.start()
        end = time.monotonic() + 5
        while not results and time.monotonic() < end:
            time.sleep(0.01)
        checker.stop()
        self.assertEqual(results, [False])

    def test_the_window_never_goes_online_in_tests(self):
        # window tests replace App.internet_check; here we check the default is the real one
        from cardiag.gui.app import App
        with patch("cardiag.netcheck.socket.create_connection") as connect:
            connect.side_effect = OSError
            self.assertFalse(App.internet_check())


if __name__ == "__main__":
    unittest.main()
