"""Step 3 "Auto scan": the topology layout, the scan progress, Quick Erase
(plan, confirmation text, the erase itself on the simulator) and the window
(side menu, Topology / List, opening a unit's codes, Quick Erase, header
icons, the Stop button, ESC, Arabic)."""

import os
import tkinter as tk
import tempfile
import time
import unittest
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import patch

from cardiag import quickscan as qs
from cardiag import topology as topo
from cardiag.brand_index import find_brand
from cardiag.diag import BlockedServiceError, load_brand
from cardiag.erase import apply_result, plan_quick_erase, run_quick_erase
from cardiag.i18n import Translator
from cardiag.obd import ObdClient
from cardiag.presentation import (path_text, quick_erase_body, quick_erase_result_body,
                                   unit_list_codes)
from cardiag.sim import SimulatedCanBus


def identify(obd):
    from cardiag.gui.app import App
    return App._collect_info(obd)


def row(section, target, result, count=None, name=None):
    return qs.SystemRow(section, target, name or f"System {target:X}", f"{target:X}", result,
                        count, answered=result in (qs.SYS_OK, qs.SYS_FAULTS))


def summary_of(n_obd=2, n_modules=7):
    results = [qs.SYS_OK, qs.SYS_FAULTS, qs.SYS_NO_ANSWER, qs.SYS_ERROR, qs.SYS_NOT_SCANNED]
    rows = [row("obd", 0x7E8 + i, qs.SYS_FAULTS if i == 0 else qs.SYS_OK, 2 if i == 0 else 0)
            for i in range(n_obd)]
    rows += [row("modules", 0x700 + i, results[i % 5], 3 if results[i % 5] == qs.SYS_FAULTS
                 else 0 if results[i % 5] == qs.SYS_OK else None) for i in range(n_modules)]
    return qs.ScanSummary(rows)


class TopologyLayoutTests(unittest.TestCase):
    def test_every_system_gets_a_box_inside_the_width(self):
        summary = summary_of()
        for width in (300, 700, 1200):
            lay = topo.layout(summary, width)
            self.assertEqual([n.key for n in lay.nodes], [r.key for r in summary.rows])
            for n in lay.nodes:
                self.assertGreaterEqual(n.x, 0)
                self.assertLessEqual(n.x + n.w, lay.width)
                self.assertGreater(n.y, lay.root.y + lay.root.h)
                self.assertLessEqual(n.y + n.h, lay.height)
            boxes = [(n.x, n.y, n.x + n.w, n.y + n.h) for n in lay.nodes]
            for i, a in enumerate(boxes):
                for b in boxes[i + 1:]:
                    overlap = a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
                    self.assertFalse(overlap, (width, a, b))
            self.assertEqual(lay.groups, [])          # one list: no OBD2 / module groups

    def test_groups_come_in_order(self):
        # ready for per-model bus data: grouped, each group below the one before
        lay = topo.layout(summary_of(), 700, group_by=lambda n: n.section)
        obd = [n for n in lay.nodes if n.section == "obd"]
        mods = [n for n in lay.nodes if n.section == "modules"]
        self.assertLess(max(n.y for n in obd), min(n.y for n in mods))

    def test_arabic_is_mirrored(self):
        summary = summary_of()
        ltr = topo.layout(summary, 800)
        rtl = topo.layout(summary, 800, rtl=True)
        for a, b in zip(ltr.nodes, rtl.nodes):
            self.assertEqual(b.x, 800 - a.x - a.w)
            self.assertEqual(a.y, b.y)
        first_row = [n for n in rtl.nodes if n.y == rtl.nodes[0].y]
        self.assertEqual(first_row[0].x, max(n.x for n in first_row))   # first on the right

    def test_colours_and_badges(self):
        lay = topo.layout(summary_of(), 900)
        for n in lay.nodes:
            self.assertEqual(n.colors, topo.COLORS[n.result])
            if n.result == qs.SYS_FAULTS:
                self.assertEqual(n.badge, str(n.count))
            else:
                self.assertIsNone(n.badge)
        self.assertEqual(topo.COLORS[qs.SYS_OK][0], "#16a34a")          # green
        self.assertEqual(topo.COLORS[qs.SYS_FAULTS][0], "#dc2626")      # red
        self.assertEqual(topo.COLORS[qs.SYS_NOT_SCANNED][0], "#2563eb")  # blue
        self.assertEqual(topo.COLORS[qs.SYS_ERROR][0], "#ea580c")       # orange
        self.assertEqual(set(topo.LEGEND), set(topo.COLORS))

    def test_every_box_is_linked_to_the_obd_box(self):
        lay = topo.layout(summary_of(), 700)
        trunk = lay.links[0].points
        self.assertEqual(trunk[0], (lay.root.x + lay.root.w // 2, lay.root.y + lay.root.h))
        for n in lay.nodes:
            self.assertTrue(any(link.points[-1] == (n.x + n.w // 2, n.y) for link in lay.links),
                            n.key)
        self.assertTrue(all(link.bus is None for link in lay.links))      # no bus data yet
        self.assertTrue(all(n.bus is None for n in lay.nodes))

    def test_ready_for_bus_data(self):
        summary = summary_of()
        lay = topo.layout(summary, 700, group_by=lambda n: "CAN-A" if n.section == "obd"
                          else "CAN-B")
        self.assertEqual({n.bus for n in lay.nodes}, {"CAN-A", "CAN-B"})
        self.assertTrue({link.bus for link in lay.links[1:]} <= {"CAN-A", "CAN-B"})

    def test_hit_and_labels(self):
        lay = topo.layout(summary_of(), 700)
        n = lay.nodes[3]
        self.assertIs(lay.hit(n.x + 5, n.y + 5), n)
        self.assertIsNone(lay.hit(1, 1))
        self.assertEqual(topo.wrap_label("ABS / VSC (skid control)"), ["ABS / VSC (skid",
                                                                     "control)"])
        long = topo.wrap_label("Instrument cluster combination meter with extra words")
        self.assertEqual(len(long), 2)
        self.assertTrue(long[-1].endswith("…"))

    def test_empty_summary(self):
        lay = topo.layout(qs.ScanSummary(), 600)
        self.assertEqual(lay.nodes, [])
        self.assertEqual(lay.links, [])


class ProgressTests(unittest.TestCase):
    def test_toyota_steps(self):
        steps = qs.scan_steps(object())
        values = [qs.progress_fraction(qs.IDENTIFY, 0, 0, steps),
                  qs.progress_fraction(qs.OBD_CODES, 0, 0, steps)]
        values += [qs.progress_fraction(qs.MODULES, n, 6, steps) for n in range(1, 7)]
        self.assertEqual(values, sorted(values))
        self.assertEqual(values[0], 0.0)
        self.assertLess(values[-1], 1.0)

    def test_generic_steps(self):
        steps = qs.scan_steps(None)
        self.assertEqual(qs.progress_fraction(qs.IDENTIFY, 0, 0, steps), 0.0)
        self.assertEqual(qs.progress_fraction(qs.OBD_CODES, 0, 0, steps), 0.5)


class QuickEraseTests(unittest.TestCase):
    def setUp(self):
        self.bus = SimulatedCanBus()
        self.obd = ObdClient(self.bus)
        self.obd.connect()
        self.toyota = load_brand("toyota")
        self.tr = Translator("en")
        self.result = qs.run_quick_scan(self.obd, self.bus, self.toyota, identify)
        self.summary = self.make_summary(self.result.dtcs, self.result.modules)

    def tearDown(self):
        self.bus.shutdown()

    def make_summary(self, dtcs, modules, tr=None):
        return qs.build_summary(self.result.info, dtcs, None, modules, self.toyota,
                                tr or self.tr)

    def test_plan_takes_every_system_with_codes(self):
        plan = plan_quick_erase(self.summary, self.result.modules)
        with_codes = [r for r in self.summary.rows if r.result == qs.SYS_FAULTS]
        self.assertEqual(plan.system_count, len(with_codes))
        self.assertTrue(plan.obd)
        self.assertTrue(plan.includes_airbag)
        self.assertEqual(sum(plan.counts.values()), self.summary.total())
        silent = {r.target for r in self.summary.rows if r.result == qs.SYS_NO_ANSWER}
        self.assertFalse(silent & {r.module.uid for r in plan.modules})

    def test_nothing_to_erase(self):
        clean = qs.ScanSummary([row("obd", 0x7E8, qs.SYS_OK, 0),
                                row("modules", 0x7B0, qs.SYS_ERROR)])
        self.assertTrue(plan_quick_erase(clean, []).empty)

    def test_confirmation_text(self):
        for lang in ("en", "ar"):
            tr = Translator(lang)
            plan = plan_quick_erase(self.make_summary(self.result.dtcs, self.result.modules, tr),
                                    self.result.modules)
            body = quick_erase_body(plan, tr)
            texts = [t for _, t in body]
            self.assertIn(("warning", tr("clear.airbag_warning")), body)
            self.assertIn(tr("clear.erased_readiness"), texts)       # OBD2 is included
            self.assertIn(tr("clear.stays_permanent"), texts)
            self.assertEqual(texts[0], tr("erase.intro", count=plan.system_count))
            airbag = next(r.module for r in plan.modules if r.module.role == "airbag")
            self.assertIn(tr("erase.item", system=airbag.name(lang),
                             count=plan.counts[airbag.name(lang)]), texts)
        no_airbag = plan_quick_erase(self.summary, self.result.modules)
        no_airbag.modules = [r for r in no_airbag.modules if r.module.role != "airbag"]
        self.assertNotIn(("warning", self.tr("clear.airbag_warning")),
                         quick_erase_body(no_airbag, self.tr))

    def test_needs_confirmation(self):
        plan = plan_quick_erase(self.summary, self.result.modules)
        with patch.object(self.obd, "clear_dtcs") as clear:
            with self.assertRaises(BlockedServiceError):
                run_quick_erase(self.obd, self.bus, self.toyota, plan, confirmed=False)
        clear.assert_not_called()

    def test_erase_on_the_simulator(self):
        before = self.summary.total()
        plan = plan_quick_erase(self.summary, self.result.modules)
        res = run_quick_erase(self.obd, self.bus, self.toyota, plan, confirmed=True)
        self.assertTrue(res.obd_outcome)
        self.assertTrue(all(v == "OK" for v in res.obd_outcome.values()))
        self.assertEqual(len(res.modules), len(plan.modules))
        self.assertTrue(all(outcome == "OK" for _, outcome, _ in res.modules))
        modules = apply_result(self.result.modules, res)
        after = self.make_summary(res.dtcs, modules)
        self.assertLess(after.total(), before)
        # permanent OBD2 codes stay until the car confirms the repair
        self.assertTrue(any(d.kind == "Permanent" for d in res.dtcs))
        body = quick_erase_result_body(res, after, self.tr, lambda e: f"ECU {e:X}",
                                       lambda o: o)
        texts = [t for _, t in body]
        self.assertIn(self.tr("erase.left_title"), texts)
        left = [r for r in after.rows if r.result == qs.SYS_FAULTS]
        for r in left:
            self.assertIn(self.tr("erase.item", system=r.name, count=r.count), texts)
        self.assertIn(self.tr("erase.left_help"), texts)

    def test_module_not_answering_the_erase(self):
        plan = plan_quick_erase(self.summary, self.result.modules)
        plan.obd_systems = []
        airbag = next(r for r in plan.modules if r.module.role == "airbag")
        with patch("cardiag.erase.clear_module", return_value="NO_ANSWER"):
            res = run_quick_erase(self.obd, self.bus, self.toyota, plan, confirmed=True)
        self.assertIsNone(res.obd_outcome)
        body = quick_erase_result_body(res, self.summary, self.tr, str, lambda o: o)
        self.assertIn(("warning", self.tr("clear.airbag_no_answer")), body)
        self.assertTrue(any(before is airbag for before, _, _ in res.modules))


def table_codes(page):
    """The codes in the open unit's Trouble codes table."""
    tree = page.codes_tree
    return [strip_marks(tree.item(i, "values")[0]) for i in tree.get_children()
            if i != "none"]


def check_unit_layout(test, app):
    """An open unit: its own menu in the main menu's place, and its buttons
    (Erase, Read, Google, YouTube) before Back in the footer."""
    test.assertEqual(app.menu.winfo_manager(), "")
    test.assertEqual(app.units_page.menu.winfo_manager(), "pack")
    test.assertEqual(app.page_buttons.winfo_manager(), "")
    test.assertEqual(app.unit_buttons.winfo_manager(), "pack")
    test.assertEqual(app.unit_buttons.pack_slaves(),
                     [app.unit_erase_btn, app.unit_read_btn, app.google_btn, app.youtube_btn])


def label_texts(widget):
    """Every label text under a widget (direction marks removed)."""
    out = []
    for child in widget.winfo_children():
        if isinstance(child, (tk.Label, ttk.Label)):
            out.append(strip_marks(str(child.cget("text"))))
        out += label_texts(child)
    return out


def strip_marks(text):
    return "".join(ch for ch in text if ch not in "\u202a\u202b\u202c\u200e\u200f")


class AutoScanWindowTests(unittest.TestCase):
    """The real step 3 window (hidden), on the simulator."""

    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"no display: {e}")
        self.root.withdraw()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"CARDIAG_SETTINGS_DIR": self.tmp.name})
        self.env.start()

    def tearDown(self):
        if hasattr(self, "app"):
            self.app.on_close()
        for _ in range(100):
            try:
                self.root.update()
            except Exception:
                break
            time.sleep(0.02)
        self.env.stop()
        self.tmp.cleanup()

    def wait(self, cond, timeout=30):
        end = time.monotonic() + timeout
        while not cond():
            if time.monotonic() > end:
                self.fail("timed out")
            self.root.update()
            time.sleep(0.02)

    def open(self, brand_key="toyota", lang="en"):
        from cardiag.gui import app as app_mod
        self.mod = app_mod
        offline = patch.object(app_mod.App, "internet_check", staticmethod(lambda: False))
        offline.start()
        self.addCleanup(offline.stop)
        with patch.object(app_mod, "list_devices", return_value=[]):
            self.app = app = app_mod.App(self.root, {"language": lang})
        app.choose_brand(find_brand(app.brand_entries, brand_key) if brand_key else None)
        app.connect()
        self.wait(lambda: app.session.state == qs.CONNECTED)
        app.read_vin()                                 # Connect does not read it
        self.wait(lambda: not app.vin_reading)
        app.continue_to_main()
        self.assertFalse(app.quick_running)                # only Fault Scan starts it
        self.assertEqual(app.session.state, qs.CONNECTED)
        self.check_before_scan(app)
        app.quick_btn.invoke()
        self.wait(lambda: not app.quick_running and not app.session.busy)
        self.root.update()
        return app

    def check_before_scan(self, app):
        """Before Fault Scan: no report, no check-engine symbol (even with the
        light on), and "Not scanned yet" right next to the progress bar."""
        self.root.update()
        self.assertTrue(app.info["mil"].mil_on)
        self.assertEqual(str(app.report_btn["state"]), "disabled")
        self.assertFalse(any(r.mil_on for r in app._summary().rows))
        self.assertFalse(any(line.mil for line in app.autoscan.list.lines.values()))
        self.assertFalse(app.autoscan.topology.canvas.find_withtag("mil"))
        self.assertEqual(app.autoscan.percent_label.winfo_manager(), "")
        # every unit listed, not scanned yet, no codes under it
        self.assertEqual(app.autoscan.list.order, [r.key for r in app._summary().rows])
        self.assertFalse(any(line.codes for line in app.autoscan.list.lines.values()))
        with patch.object(self.mod.dialogs, "message") as message, \
                patch.object(self.mod, "ask_details") as details:
            app.save_report()                          # the side menu's Report too
        details.assert_not_called()
        self.assertEqual(message.call_args.args[3], app.tr("report.scan_first"))

    def click(self, key, double=False):
        view = self.app.autoscan.topology
        n = view.layout.node(key)
        event = SimpleNamespace(x=n.x + n.w // 2, y=n.y + n.h // 2)
        (view._double if double else view._click)(event)

    def test_menu_and_pages(self):
        app = self.open()
        # the three pages (and the session log at the bottom); Report is a footer button
        self.assertEqual(app.menu.keys(), ["auto_scan", "units", "live", "log"])
        self.assertEqual(app.menu.active, "auto_scan")
        engine = next(r for r in app._summary().rows if r.obd_ecu == app.obd.engine_ecu)
        for key, page in (("units", app.units_tab), ("live", app.units_tab),
                          ("log", app.log_tab), ("auto_scan", app.vehicle_tab)):
            app.menu.invoke(key)
            self.root.update()
            self.assertEqual(app.nb.select(), str(page))
            self.assertEqual(app.menu.active, key)
            if key == "units":                   # the tiles, no unit open
                self.assertIsNone(app.open_unit)
                self.assertEqual(app.units_page.grid_view.winfo_manager(), "pack")
            if key == "live":                    # Live data is the engine's unit page
                self.assertEqual((app.open_unit, app.unit_section), (engine.key, "live"))
        self.assertIsNone(app.open_unit)         # another page closes the unit

    def test_generic_mode_control_units_are_the_obd_units(self):
        app = self.open("lexus")
        app.show_page("units")
        self.assertEqual(app.nb.select(), str(app.units_tab))
        self.assertEqual(app.units_page.order, ["obd:7E8", "obd:7E9"])
        # without module data, ECU information has no module part
        app.open_unit_page("obd:7E9", "info")
        texts = label_texts(app.units_page.info_view.inner)
        self.assertIn(app.tr("unitpage.protocol_obd"), texts)
        self.assertNotIn(app.tr("unitpage.unverified"), texts)

    def test_topology_and_list(self):
        app = self.open()
        page = app.autoscan
        summary = app._summary()
        self.assertEqual(page.total_var.get(), app.T("autoscan.dtcs", count=summary.total()))
        self.assertEqual(float(page.progress["value"]), 1.0)
        self.assertEqual(page.percent.get(), "100%")
        self.assertEqual(page.percent_label.winfo_manager(), "pack")
        self.assertEqual(str(app.report_btn["state"]), "normal")
        lay = page.topology.layout
        self.assertEqual([n.key for n in lay.nodes], [r.key for r in summary.rows])
        cluster = next(r for r in summary.rows if r.result == qs.SYS_NO_ANSWER)
        self.assertEqual(lay.node(cluster.key).colors, topo.COLORS[qs.SYS_NO_ANSWER])
        self.assertEqual(str(app.enter_btn["state"]), "disabled")
        # a click selects in both views, without opening
        abs_row = next(r for r in summary.rows if r.name.startswith("ABS"))
        self.click(abs_row.key)
        self.assertEqual(app.selected_system, abs_row.key)
        self.assertEqual(page.list.selected, abs_row.key)
        self.assertEqual(app.nb.select(), str(app.vehicle_tab))
        self.assertEqual(str(app.enter_btn["state"]), "normal")
        # the List view follows, and a list click moves the topology selection
        page.show_view("list")
        self.root.update()
        self.assertEqual(page.list_frame.winfo_manager(), "pack")
        self.assertEqual(page.topology_frame.winfo_manager(), "")
        engine = summary.rows[0]
        lines = page.list.lines
        self.assertEqual(page.list.order[0], engine.key)
        # the yellow check-engine symbol: only on the engine unit, in both views
        self.assertEqual([r.key for r in summary.rows if r.mil_on], [engine.key])
        self.assertEqual([k for k, ln in lines.items() if ln.mil], [engine.key])
        self.assertIs(lines[engine.key].mil.master, lines[engine.key].frame)
        page.show_view("topology")
        self.root.update()
        marks = page.topology.canvas.find_withtag("mil")
        self.assertTrue(marks)
        node = page.topology.layout.node(engine.key)
        mx = page.topology.canvas.bbox("mil")[0]
        self.assertTrue(node.x - 2 <= mx <= node.x + node.w)
        page.show_view("list")
        self.root.update()
        # numbered lines: the full name, "Fault | 4", the arrow; the codes under it
        first = lines[engine.key]
        self.assertEqual(first.name.cget("text"), "Engine Control Module (ECM)")
        self.assertEqual(first.status.cget("text"), app.tr("autoscan.fault_count", count=4))
        self.assertEqual(len(first.codes), engine.count)
        self.assertEqual([c[0] for c in first.codes][:2], ["P0171", "P0301"])
        self.assertIn(app.tr("kind.Permanent"), [c[2] for c in first.codes])
        cluster_row = next(r for r in summary.rows if r.result == qs.SYS_NO_ANSWER)
        self.assertEqual(lines[cluster_row.key].name.cget("text"), cluster_row.full_name)
        self.assertEqual(lines[cluster_row.key].codes, [])
        # a click on a line selects it in both views, without opening
        page.list._click(engine.key)
        self.assertEqual(page.topology.selected, engine.key)
        self.assertEqual(app.nb.select(), str(app.vehicle_tab))
        # the arrow opens the unit's page, on its fault codes
        first.arrow.event_generate("<Button-1>", x=10, y=10)
        self.root.update()
        units = app.units_page
        self.assertEqual(app.open_unit, engine.key)
        self.assertEqual(app.nb.select(), str(app.units_tab))
        self.assertEqual(units.unit_view.winfo_manager(), "pack")
        self.assertEqual(units.section, "codes")
        self.assertEqual(units.unit_name.get(), app.U(engine.name))
        check_unit_layout(self, app)
        self.assertEqual(table_codes(units),
                         [c for c, _, _ in unit_list_codes(engine, app.tr)])
        self.assertEqual(units.section_title.get(), app.T("unitpage.menu.codes"))
        self.assertIn(path_text([app.tr("menu.auto_scan"), engine.name,
                                 app.tr("unitpage.menu.codes")]), strip_marks(app.path_var.get()))
        # Esc goes back to Auto scan first, not to step 2; the main menu returns
        app.esc_btn.invoke()
        self.assertEqual(app.menu.winfo_manager(), "pack")
        self.assertEqual(app.unit_buttons.winfo_manager(), "")
        self.assertIsNone(app.open_unit)
        self.assertEqual(app.nb.select(), str(app.vehicle_tab))
        self.assertEqual(app.screen, "main")
        # in Topology a double-click opens it; Enter System too
        page.show_view("topology")
        self.click(abs_row.key, double=True)
        self.assertEqual(app.nb.select(), str(app.units_tab))
        self.assertEqual(app.open_unit, abs_row.key)
        self.assertEqual(units.unit_status.get(), app.U(
            app.tr("autoscan.unit_status", result=app.tr("summary.result.faults"),
                   codes=app.tr("autoscan.unit_codes", count=abs_row.count))))
        # the selection, the open unit and its section survive a language change
        app.show_unit_section("info")
        app.change_language("ar")
        self.assertEqual(app.autoscan.topology.selected, abs_row.key)
        self.assertEqual(app.units_page.open_key, abs_row.key)
        self.assertEqual(app.units_page.section, "info")
        check_unit_layout(self, app)

    def test_quick_erase(self):
        app = self.open()
        before = app._summary().total()
        self.assertEqual(str(app.erase_btn["state"]), "normal")
        bodies = []

        def ask(parent, tr, title, body, buttons, **kw):
            bodies.append(body)
            return "clear"
        with patch.object(self.mod.dialogs, "ask", side_effect=ask), \
                patch.object(self.mod.dialogs, "message",
                             side_effect=lambda p, tr, t, body, **kw: bodies.append(body)):
            app.erase_btn.invoke()
            self.wait(lambda: not app.clear_pending and len(bodies) == 2)
        confirm, result = bodies
        self.assertIn(("warning", app.tr("clear.airbag_warning")), confirm)
        after = app._summary().total()
        self.assertLess(after, before)
        self.assertIn(("heading", app.tr("erase.left_title")), result)
        self.assertEqual(app.status_text, app.tr("erase.done", codes=after))
        self.assertEqual(app.autoscan.total_var.get(), app.T("autoscan.dtcs", count=after))
        # the clear turned the warning light off: no yellow symbol any more
        self.assertFalse(app.info["mil"].mil_on)
        self.assertFalse(any(r.mil_on for r in app._summary().rows))
        self.assertFalse(any(line.mil for line in app.autoscan.list.lines.values()))
        self.assertFalse(app.autoscan.topology.canvas.find_withtag("mil"))

    def test_quick_erase_cancelled_or_low_battery(self):
        app = self.open()
        before = app._summary().total()
        with patch.object(self.mod.dialogs, "ask", return_value="cancel"):
            app.quick_erase()
            self.wait(lambda: not app.clear_pending)
        self.assertEqual(app._summary().total(), before)
        app.bus.sim_battery_voltage = 11.2
        with patch.object(self.mod.dialogs, "ask_yes_no", return_value=False) as warn, \
                patch.object(self.mod.dialogs, "ask") as confirm:
            app.quick_erase()
            self.wait(lambda: not app.clear_pending)
        warn.assert_called_once()
        confirm.assert_not_called()
        self.assertEqual(app._summary().total(), before)

    def test_header_icons(self):
        from cardiag.presentation import BATTERY_COLORS
        app = self.open()
        icons = app.status_icons
        # battery: icon colour from the voltage (the simulator reads 12.4 V)
        self.assertEqual(icons.volts, app.info.get("battery"))
        self.assertEqual(icons.battery_color, BATTERY_COLORS["ok"])
        for volts, level in ((11.8, "low"), (11.2, "bad"), (12.6, "ok")):
            app._show_battery(volts)
            self.assertEqual(icons.battery_color, BATTERY_COLORS[level], volts)
            self.assertEqual(icons.battery_value.cget("fg"), BATTERY_COLORS[level])
        # VCI: connected, and the hover text names the interface
        self.assertEqual(icons.vci_name, app.tr("device.simulator"))
        self.assertTrue(icons.tips["vci"].text.startswith(
            app.U(app.tr("header.vci_on", name=app.tr("device.simulator")))))
        # internet: the (patched) check said offline, through the window queue
        self.wait(lambda: app.online is False)
        self.root.update()
        self.assertIs(icons.online, False)
        self.assertEqual(icons.tips["internet"].text, app.U(app.tr("header.net_off")))
        self.assertGreaterEqual(app.net_checker.interval, 30)
        # odometer: read on Connect, next to the icons
        from cardiag.presentation import odometer_text
        self.assertIsNotNone(app.info.get("odometer"))
        self.assertEqual(icons.odo.cget("text"), app.U(odometer_text(app.info["odometer"], app.tr)))
        self.assertIn(app.tr("unit.km"), icons.odo.cget("text"))
        app._show_info({**app.info, "odometer": None})
        self.assertEqual(icons.odo.cget("text"), app.U(app.tr("bar.odo", value="--")))
        # the icons sit side by side in the top bar; the old battery text is gone
        self.assertEqual(icons.winfo_manager(), "pack")
        self.assertNotIn(app.batt_var._name, [str(w.cget("textvariable"))
                                              for w in icons.master.winfo_children()
                                              if "textvariable" in w.keys()])

    def test_stop_takes_the_place_of_fault_scan(self):
        app = self.open()
        self.assertIs(app.stop_btn.master, app.quick_btn.master)
        # the footer shows Report, Quick Erase, Fault Scan, Enter System (and Back)
        self.assertEqual(app.quick_btn.master.pack_slaves(),
                         [app.report_btn, app.erase_btn, app.quick_btn, app.enter_btn])
        app.quick_scan()
        self.wait(lambda: app.quick_running)
        self.root.update()
        order = app.quick_btn.master.pack_slaves()
        self.assertEqual(order, [app.report_btn, app.erase_btn, app.stop_btn, app.enter_btn])
        self.assertEqual(str(app.stop_btn["state"]), "normal")
        app.stop_btn.invoke()
        self.wait(lambda: not app.quick_running and not app.session.busy)
        self.root.update()
        self.assertEqual(app.quick_btn.master.pack_slaves(),
                         [app.report_btn, app.erase_btn, app.quick_btn, app.enter_btn])

    def test_page_buttons_only_on_auto_scan(self):
        app = self.open()
        page_buttons = (app.report_btn, app.erase_btn, app.quick_btn, app.stop_btn, app.enter_btn)
        for b in page_buttons:
            self.assertEqual(str(b.cget("style")), "Footer.TButton")
        self.assertEqual(str(app.esc_btn.cget("style")), "Footer.TButton")
        self.assertEqual(app.page_buttons.winfo_manager(), "pack")
        for key in ("units", "live", "log"):
            app.menu.invoke(key)
            self.root.update()
            self.assertEqual(app.page_buttons.winfo_manager(), "", key)
            self.assertEqual(app.esc_btn.winfo_manager(), "pack", key)      # Back everywhere
        app.menu.invoke("auto_scan")
        self.root.update()
        self.assertEqual(app.page_buttons.winfo_manager(), "pack")
        order = app.esc_btn.master.pack_slaves()
        self.assertEqual(order.index(app.page_buttons) + 1, order.index(app.esc_btn))
        # Esc still works from another page: first it closes the open unit
        app.menu.invoke("live")
        app.esc_btn.invoke()
        self.assertIsNone(app.open_unit)
        self.assertEqual(app.screen, "main")
        app.esc_btn.invoke()
        self.wait(lambda: app.screen == "connect")

    def test_footer_has_the_vin_above_the_car(self):
        app = self.open()
        vin, car = app.footer_vin, app.footer_car
        self.assertEqual(str(vin.cget("textvariable")), str(app.info_vars["vin"]))
        self.assertEqual(str(car.cget("textvariable")), str(app.info_vars["brand"]))
        self.assertIs(vin.master, car.master)
        self.assertEqual((vin.pack_info()["side"], car.pack_info()["side"]), ("top", "top"))
        self.assertEqual(app.info_vars["vin"].get(), app.tr("footer.vin", vin=app.info["vin"]))
        self.assertEqual(app.info_vars["brand"].get(), app.tr("footer.info", car="Toyota / 2002"))
        self.assertIs(app.footer_info.master, app.footer_bar)                # in the footer
        self.assertEqual(app.footer_info.winfo_children(), [vin.master])     # nothing else
        # the header path: make > year > page, following the page
        self.assertEqual(app.path_var.get(), "Toyota > 2002 > " + app.tr("menu.auto_scan"))
        app.show_page("units")
        self.assertTrue(app.path_var.get().endswith(app.tr("menu.units")))
        app.show_page("auto_scan")
        # the protocol moved into the VCI hover text
        self.assertIn(app.info["protocol"], app.status_icons.tips["vci"].text)

    def test_small_window_cuts_nothing(self):
        app = self.open()
        self.root.deiconify()
        try:
            for lang in ("en", "ar"):
                if lang == "ar":
                    app.change_language("ar")
                for key in ("auto_scan", "units", "info", "codes", "live"):
                    if key in ("info", "codes", "live"):
                        app.open_unit_page(app._summary().rows[0].key, key)
                    else:
                        app.show_page(key)
                    for size in ("980x620", "1280x820"):
                        self.root.geometry(size)
                        for _ in range(5):
                            self.root.update()
                            time.sleep(0.02)
                        where = (lang, key, size)
                        bar = app.footer_bar
                        for w in (app.footer_vin, app.footer_car):
                            self.assertGreaterEqual(w.winfo_width(), w.winfo_reqwidth(), where)
                        extra = {"auto_scan": app.page_buttons,
                                 "units": None}.get(key, app.unit_buttons)
                        buttons = [app.esc_btn] + (extra.pack_slaves() if extra else [])
                        for b in buttons:
                            self.assertGreaterEqual(b.winfo_width(), b.winfo_reqwidth(), where)
                            x = b.winfo_rootx() - bar.winfo_rootx()
                            self.assertGreaterEqual(x, 0, where)
                            self.assertLessEqual(x + b.winfo_width(), bar.winfo_width(), where)
                        if key == "units":
                            self.assertFalse(app.footer_wrapped, where)     # only Back: one line
                        if key != "auto_scan":
                            self.assertFits(app, key, where)
                        hint = app.autoscan.hint
                        if key == "auto_scan" and app.autoscan.hint_var.get():
                            self.assertGreaterEqual(hint.winfo_width(), hint.winfo_reqwidth(),
                                                    where)
            # the units area takes most of the window height
            app.show_page("auto_scan")
            self.root.geometry("1280x820")
            for _ in range(5):
                self.root.update()
                time.sleep(0.02)
            self.assertGreater(app.autoscan.winfo_height(), 0.6 * self.root.winfo_height())
        finally:
            self.root.withdraw()

    def assertFits(self, app, key, where):
        """The unit page's controls are whole and inside the window."""
        units = app.units_page
        if key == "units":
            widgets = list(units.tiles.values())[:1]
        else:
            widgets = [row for row, *_ in units.menu.rows.values()]
            widgets += {"info": [], "codes": [units.codes_tree],
                        "live": [app.live_start_btn, app.live_stop_btn, app.live_interval_box,
                                 *app.graph_combos]}[key]
        page_x = units.winfo_rootx()
        for w in widgets:
            self.assertTrue(w.winfo_ismapped(), (where, w))          # not pushed out of view
            self.assertGreaterEqual(w.winfo_width(), min(w.winfo_reqwidth(), 60), (where, w))
            x = w.winfo_rootx() - page_x
            self.assertGreaterEqual(x, 0, (where, w))
            self.assertLessEqual(x + w.winfo_width(), units.winfo_width(), (where, w))
            y = w.winfo_rooty() - units.winfo_rooty()
            self.assertLessEqual(y + w.winfo_height(), units.winfo_height(), (where, w))
        if key == "live":                        # every table column is shown
            tree = app.live_tree
            total = sum(int(tree.column(c, "width")) for c in tree["columns"])
            self.assertLessEqual(total, tree.winfo_width(), where)

    def test_esc_goes_back_to_step_two(self):
        app = self.open()
        app.esc_btn.invoke()
        self.wait(lambda: app.screen == "connect")

    def test_arabic_layout_is_mirrored(self):
        app = self.open(lang="ar")
        self.assertEqual(app.menu.pack_info()["side"], "right")
        lay = app.autoscan.topology.layout
        first_row = [n for n in lay.nodes if n.y == lay.nodes[0].y]
        self.assertEqual(first_row[0].x, max(n.x for n in first_row))
        first = app.autoscan.list.lines[app.autoscan.list.order[0]]
        self.assertEqual(first.name.pack_info()["side"], "right")     # name on the right
        self.assertEqual(first.arrow.pack_info()["side"], "left")     # the arrow on the left
        self.assertIn("2002", app.info_vars["brand"].get())


if __name__ == "__main__":
    unittest.main()
