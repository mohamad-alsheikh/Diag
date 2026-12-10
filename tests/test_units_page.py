"""Step 3 "Control units": the tiles, one control unit's page (ECU
information, Fault codes, Live data), clearing one unit's codes, and the
texts built for it in presentation.py. The window tests run on the simulator."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

try:
    from tests import test_autoscan as base         # run from the repository folder
except ImportError:
    import test_autoscan as base                    # discover -s tests
from cardiag import quickscan as qs
from cardiag.i18n import Translator
from cardiag.presentation import (clear_explanation, live_pids_for, module_clear_body,
                                   unit_clear_body, unit_info_sections, unit_list_codes,
                                   units_count_text)
from cardiag.sim.vehicle import SIM_VIN
from cardiag.topology import COLORS

EN = Translator("en")


def module(role="engine", verified=False, notes=""):
    return SimpleNamespace(role=role, verified=verified, source="test source", notes=notes,
                           key=role, address_text="7E0/7E8", name=lambda lang: role.title(),
                           names={"en": role.title()})


def merged_row(**kw):
    values = dict(section="modules", target=0x7E8FF, name="Engine (ECM)", address="7E0/7E8",
                  result=qs.SYS_FAULTS, count=4, answered=True, obd_ecu=0x7E8,
                  module_uid=0x7E8FF, obd_count=3, module_count=2)
    values.update(kw)
    return qs.SystemRow(**values)


class UnitTextTests(unittest.TestCase):
    def test_info_of_a_merged_unit(self):
        ident = SimpleNamespace(name=lambda lang: "VIN stored in the module")
        result = SimpleNamespace(module=module(), protocol="kwp", answered=True,
                                 ident=[(ident, "VIN123")])
        sections, notes = unit_info_sections(merged_row(), result, "ECM EngineControl", EN)
        titles = [t for t, _ in sections]
        self.assertEqual(titles, [EN("unitpage.info_unit"), EN("unitpage.info_obd"),
                                  EN("modules.ident_title")])
        unit = dict(sections[0][1])
        self.assertEqual(unit[EN("unitpage.info_name")], "Engine (ECM)")
        self.assertEqual(unit[EN("unitpage.info_address")], "7E0/7E8")
        self.assertEqual(unit[EN("unitpage.info_protocol")],
                         f"{EN('modules.protocol.kwp')} + {EN('unitpage.protocol_obd')}")
        self.assertEqual(dict(sections[1][1]), {EN("unitpage.info_obd_reply"): "7E8",
                                                EN("unitpage.info_obd_name"): "ECM EngineControl"})
        self.assertEqual(sections[2][1], [("VIN stored in the module", "VIN123")])
        self.assertEqual(notes, [EN("unitpage.unverified"),
                                 EN("modules.source", source="test source")])

    def test_info_of_an_obd_only_unit_and_a_silent_module(self):
        row = qs.SystemRow("obd", 0x7E9, "Transmission", "7E9", qs.SYS_OK, 0, obd_ecu=0x7E9)
        sections, notes = unit_info_sections(row, None, None, EN)
        self.assertEqual(dict(sections[0][1])[EN("unitpage.info_protocol")],
                         EN("unitpage.protocol_obd"))
        self.assertEqual(dict(sections[1][1])[EN("unitpage.info_obd_name")], "-")
        self.assertEqual(notes, [])
        # a module that did not answer: no identification, still its data source
        silent = SimpleNamespace(module=module("cluster", notes="A note."), protocol=None,
                                 answered=False, ident=[])
        row = merged_row(obd_ecu=None, result=qs.SYS_NO_ANSWER, count=None)
        sections, notes = unit_info_sections(row, silent, None, EN)
        self.assertEqual([t for t, _ in sections], [EN("unitpage.info_unit")])
        self.assertEqual(dict(sections[0][1])[EN("unitpage.info_protocol")], "-")
        self.assertIn("A note.", notes)
        verified = SimpleNamespace(module=module(verified=True), protocol="uds", answered=True,
                                   ident=[])
        _, notes = unit_info_sections(merged_row(), verified, None, EN)
        self.assertEqual(notes[:2], [EN("modules.no_ident"), EN("unitpage.verified")])

    def test_live_pids_of_one_unit(self):
        supported = {0x7E8: {0x01, 0x0C, 0x05}, 0x7E9: {0x0D}}
        self.assertEqual(live_pids_for(supported, 0x7E8), [0x05, 0x0C])   # 01 is not live
        self.assertEqual(live_pids_for(supported, 0x7E9), [0x0D])
        self.assertEqual(live_pids_for(supported, 0x7B8), [])
        self.assertEqual(live_pids_for(supported, None), [])

    def test_clear_body(self):
        note = ("warning", EN("unitpage.clear_obd_note"))
        # the engine: OBD2 and module codes -> the module dialog plus the OBD2 note
        body = unit_clear_body(merged_row(), module(), EN)
        self.assertEqual(body[0], module_clear_body(module(), EN)[0])
        self.assertEqual(body[1], note)
        # OBD2 codes only -> the OBD2 dialog plus the note
        body = unit_clear_body(merged_row(module_uid=None, module_count=None), None, EN)
        self.assertEqual(body[0], clear_explanation(EN)[0])
        self.assertIn(note, body)
        # the airbag module only -> its dialog with the airbag warning, no OBD2 note
        body = unit_clear_body(merged_row(obd_ecu=None, obd_count=None), module("airbag"), EN)
        self.assertIn(("warning", EN("clear.airbag_warning")), body)
        self.assertNotIn(note, body)

    def test_count_text(self):
        summary = qs.ScanSummary([merged_row(), merged_row(target=1, count=2)])
        self.assertEqual(units_count_text(summary, EN), EN("unitpage.count", units=2, codes=6))
        ar = Translator("ar")
        self.assertIn("6", units_count_text(summary, ar))


class UnitsPageWindowTests(unittest.TestCase):
    """The real step 3 window (hidden), on the simulator."""

    setUp = base.AutoScanWindowTests.setUp
    tearDown = base.AutoScanWindowTests.tearDown
    wait = base.AutoScanWindowTests.wait
    open = base.AutoScanWindowTests.open
    check_before_scan = base.AutoScanWindowTests.check_before_scan

    def unit(self, role):
        app = self.app
        uid = next(m.uid for m in app.brand.modules if m.role == role)
        return app.units_page.rows[f"modules:{uid:X}"]

    def check_tiles(self, lang):
        app = self.open(lang=lang)
        app.show_page("units")
        self.root.update()
        page, summary = app.units_page, app._summary()
        self.assertEqual(page.order, [r.key for r in summary.rows])      # one tile per unit
        self.assertEqual(sum(1 for r in summary.rows if r.obd_ecu == 0x7E8), 1)  # one engine
        for r in summary.rows:
            tile = page.tiles[r.key]
            self.assertEqual(base.strip_marks(tile.name.cget("text")).replace("\n", " "), r.name)
            self.assertEqual(tile.status.cget("bg"), COLORS[r.result][0])
            if r.count:
                self.assertIn(str(r.count), tile.count.cget("text"))
        self.assertIn(str(summary.total()), page.count_var.get())
        first = page.tiles[page.order[0]].grid_info()
        # in Arabic the first tile is on the right
        self.assertEqual(int(first["column"]), page.columns - 1 if lang == "ar" else 0)

    def test_tiles_match_the_summary(self):
        self.check_tiles("en")

    def test_tiles_are_mirrored_in_arabic(self):
        self.check_tiles("ar")

    def test_open_a_unit_and_its_sections(self):
        app = self.open()
        app.show_page("units")
        self.root.update()
        page = app.units_page
        engine = self.unit("engine")
        bus = app.bus
        # opening a unit and its sections sends nothing to the car
        with patch.object(bus, "send", side_effect=AssertionError("no request")):
            page.tiles[engine.key].event_generate("<Button-1>")
            self.root.update()
            self.assertEqual(app.open_unit, engine.key)
            self.assertEqual(page.grid_view.winfo_manager(), "")
            self.assertEqual(page.section, "codes")
            base.check_unit_layout(self, app)
            self.assertEqual(page.menu.keys(), ["info", "codes", "live"])
            # ECU information: what was read during the scan
            page.menu.invoke("info")
            self.root.update()
            self.assertEqual(page.frames["info"].winfo_manager(), "pack")
            self.assertEqual(page.frames["codes"].winfo_manager(), "")
            texts = base.label_texts(page.info_view.inner)
            for text in (engine.name, engine.address, "7E8", "ECM EngineControl",
                         f"{app.tr('modules.protocol.kwp')} + OBD2",
                         app.tr("unitpage.unverified")):
                self.assertIn(text, texts)
            self.assertIn(SIM_VIN, texts)                  # read from the module (simulator VIN)
            # Fault codes: the merged codes, with the web search
            page.menu.invoke("codes")
            self.root.update()
            self.assertEqual(base.table_codes(page),
                             [c for c, _, _ in unit_list_codes(engine, app.tr)])
            self.assertEqual(str(app.google_btn["state"]), "disabled")
            page.codes_tree.selection_set("c0")
            self.root.update()
            self.assertEqual(app.unit_search["code"], base.table_codes(page)[0])
            self.assertEqual(str(app.google_btn["state"]), "normal")
            self.assertEqual(str(app.youtube_btn["state"]), "normal")
            # Live data: the engine answers OBD2
            page.menu.invoke("live")
            self.root.update()
            self.assertEqual(page.live_host.winfo_manager(), "pack")
            self.assertEqual(page.live_none.winfo_manager(), "")
            self.assertEqual(app.menu.active, "live")
            pids = [int(i) for i in app.pid_tree.get_children()]
            self.assertEqual(pids, live_pids_for(app.obd.supported, 0x7E8))
        # Esc returns to the tiles, with the main menu
        app.esc_btn.invoke()
        self.assertEqual(app.menu.winfo_manager(), "pack")
        self.assertIsNone(app.open_unit)
        self.assertEqual(page.grid_view.winfo_manager(), "pack")
        self.assertEqual(app.menu.active, "units")
        self.assertEqual(app.screen, "main")

    def test_live_data_only_for_units_that_answer_obd2(self):
        app = self.open()
        abs_row, tcm = self.unit("abs"), self.unit("transmission")
        app.open_unit_page(abs_row.key, "live")
        self.root.update()
        page = app.units_page
        self.assertEqual(page.live_none.winfo_manager(), "pack")
        self.assertEqual(page.live_host.winfo_manager(), "")
        self.assertIn(app.tr("unitpage.live_none"),
                      [base.strip_marks(t) for t in base.label_texts(page.live_none)])
        # the transmission answers OBD2 on 7E9: its own values, read from 7E9
        self.assertEqual(tcm.obd_ecu, 0x7E9)
        app.open_unit_page(tcm.key, "live")
        self.root.update()
        self.assertEqual(page.live_host.winfo_manager(), "pack")
        self.assertEqual([int(i) for i in app.pid_tree.get_children()], [0x0D])
        app.pid_tree.selection_set("13")
        with patch.object(app.obd, "read_pids", wraps=app.obd.read_pids) as read:
            app.start_live()
            self.wait(lambda: 0x0D in app.live_values)
            app.stop_live()
            self.wait(lambda: not app.live_running)
        self.assertTrue(all(c.kwargs.get("ecu") == 0x7E9 for c in read.call_args_list))
        # another unit stops live data and starts from an empty table
        app.open_unit_page(self.unit("engine").key, "live")
        self.assertEqual(app.live_values, {})
        self.assertEqual(app.live_ecu, 0x7E8)

    def test_clear_one_unit_with_confirmation(self):
        app = self.open()
        mod = self.mod
        abs_row = self.unit("abs")
        app.open_unit_page(abs_row.key, "codes")
        self.root.update()
        page = app.units_page
        self.assertEqual(str(app.unit_erase_btn["state"]), "normal")
        asked, shown = [], []

        def ask(parent, tr, title, body, buttons, **kw):
            asked.append((title, body))
            return "clear"
        with patch.object(mod.dialogs, "ask", side_effect=ask), \
                patch.object(mod.dialogs, "message",
                             side_effect=lambda p, tr, t, body, **kw: shown.append((t, body))):
            app.unit_erase_btn.invoke()
            self.wait(lambda: not app.clear_pending and shown)
        title, body = asked[0]
        self.assertEqual(title, app.tr("unitpage.clear_title", unit=abs_row.name))
        self.assertEqual(body[0][0], "intro")
        self.assertNotIn(("warning", app.tr("unitpage.clear_obd_note")), body)  # no OBD2 codes
        after = app.units_page.rows[abs_row.key]
        self.assertLess(after.count, abs_row.count)
        self.assertEqual(shown[0][0], title)
        # the result lists only this unit
        others = [r.name for r in app._summary().rows if r.key != abs_row.key and r.count]
        self.assertTrue(all(f"{name}" not in str(shown[0][1]) for name in others))

    def test_clear_cancelled_airbag_and_low_battery(self):
        app = self.open()
        mod = self.mod
        airbag, engine = self.unit("airbag"), self.unit("engine")
        before = app._summary().total()
        app.open_unit_page(airbag.key, "codes")
        with patch.object(mod.dialogs, "ask", return_value="cancel") as confirm:
            app.clear_unit_codes()
            self.wait(lambda: not app.clear_pending)
        body = confirm.call_args.args[3]
        self.assertIn(("warning", app.tr("clear.airbag_warning")), body)
        self.assertEqual(app._summary().total(), before)
        # the engine (OBD2 + module codes): one dialog with the OBD2 note
        app.open_unit_page(engine.key, "codes")
        with patch.object(mod.dialogs, "ask", return_value="cancel") as confirm:
            app.clear_unit_codes()
            self.wait(lambda: not app.clear_pending)
        self.assertIn(("warning", app.tr("unitpage.clear_obd_note")), confirm.call_args.args[3])
        # a low battery asks first; "no" stops before the confirmation
        app.bus.sim_battery_voltage = 11.2
        with patch.object(mod.dialogs, "ask_yes_no", return_value=False) as warn, \
                patch.object(mod.dialogs, "ask") as confirm:
            app.clear_unit_codes()
            self.wait(lambda: not app.clear_pending)
        warn.assert_called_once()
        confirm.assert_not_called()
        self.assertEqual(app._summary().total(), before)
        # a unit that did not answer has nothing to clear
        silent = next(r for r in app.units_page.rows.values() if r.result == qs.SYS_NO_ANSWER)
        app.open_unit_page(silent.key, "codes")
        self.assertEqual(str(app.unit_erase_btn["state"]), "disabled")

    def test_read_codes_again(self):
        """Read asks this unit again, read-only, and shows what it answers now."""
        app = self.open()
        abs_row = self.unit("abs")
        app.open_unit_page(abs_row.key, "codes")
        self.root.update()
        self.assertEqual(str(app.unit_read_btn["state"]), "normal")
        page = app.units_page
        before = base.table_codes(page)
        # module requests all pass services.check(): none may allow a clear,
        # and nothing clears through OBD2 (Mode 04)
        from cardiag.diag import services
        from cardiag.obd.client import ObdClient
        with patch.object(services, "check", wraps=services.check) as check,                 patch.object(ObdClient, "clear_dtcs", side_effect=AssertionError("clear")):
            app.unit_read_btn.invoke()
            self.assertEqual(str(app.unit_read_btn["state"]), "disabled")
            self.wait(lambda: not app.unit_reading)
        self.root.update()
        self.assertTrue(check.call_args_list)
        for call in check.call_args_list:
            self.assertFalse(call.args[2] if len(call.args) > 2 else
                             call.kwargs.get("allow_clear", False))
            self.assertNotEqual(call.args[1][0], 0x14)
        self.assertEqual(base.table_codes(page), before)
        self.assertEqual(app.open_unit, abs_row.key)
        self.assertEqual(app.status_var.get(), app.U(app.tr(
            "unitpage.read_done", count=app.units_page.rows[abs_row.key].count)))


if __name__ == "__main__":
    unittest.main()
