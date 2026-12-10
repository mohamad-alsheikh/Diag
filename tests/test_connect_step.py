"""Step 2, "Connect and identify": typed VINs, the WMI -> make lookup, brand
families, what the page allows, and the flow between the three steps (on the
simulator). All VINs here are made up or the simulator's."""

import os
import tempfile
import time
import unittest
from unittest.mock import patch

from cardiag import brand_index as bi
from cardiag import connect_flow as cf
from cardiag import vin as V
from cardiag.diag import BrandDataError
from cardiag.sim.vehicle import SIM_VIN
from cardiag.vehicle_ident import FOUND, NO_DATABASE, SRC_TECH, VehicleIdent

try:
    from tests import vpic_fixture
except ImportError:                       # run from inside tests/
    import vpic_fixture

TOYOTA_VIN = "JTDBR32E720123456"     # the simulator's VIN
LEXUS_VIN = "JTHBK1GG5E2123456"
NISSAN_VIN = "JN1AZ4EH5FM123456"
KIA_VIN = "KNAFX4A68F5123456"
GENESIS_VIN = "KMTG34LA1MU123456"
HYUNDAI_VIN = "KMHD84LF5JU123456"
INFINITI_VIN = "JNKCV61F59M123456"
VW_VIN = "WVWZZZ1KZBW123456"
AUDI_VIN = "WAUZZZ8V5JA123456"
PORSCHE_VIN = "WP0ZZZ99ZJS123456"
SKODA_VIN = "TMBJG7NE5J0123456"
SEAT_VIN = "VSSZZZ5FZJR123456"
JEEP_VIN = "1C4RJFAG5FC123456"     # FCA US WMI: shared by Chrysler, Dodge, Jeep and RAM
UNKNOWN_VIN = "XTAZZZ1KZBW123456"   # a WMI that is not in our list
UNLISTED_PREFIX_VIN = "JTXZZZ1KZBW123456"  # JT is not a complete WMI


def brand(key):
    return bi.find_brand(bi.load_brand_index(), key)


class TypedVinTests(unittest.TestCase):
    def test_valid_vin_is_cleaned(self):
        self.assertIsNone(V.vin_error(" jtdbr32e7-20123456 "))
        self.assertEqual(V.normalize_vin(" jtdbr32e7-20123456 "), TOYOTA_VIN)

    def test_errors(self):
        self.assertEqual(V.vin_error(""), "vin.err_empty")
        self.assertEqual(V.vin_error("   "), "vin.err_empty")
        self.assertEqual(V.vin_error("JTDBR32E72012345"), "vin.err_length")      # 16
        self.assertEqual(V.vin_error("JTDBR32E7201234567"), "vin.err_length")    # 18
        for letter in "IOQ":
            self.assertEqual(V.vin_error("JTDBR32E72012345" + letter), "vin.err_ioq")
        self.assertEqual(V.vin_error("JTDBR32E72012345*"), "vin.err_chars")
        self.assertEqual(V.vin_error("JTDBR32E72012345é"), "vin.err_chars")

    def test_error_texts_exist_with_count(self):
        from cardiag.i18n import Translator
        for lang in ("en", "ar"):
            tr = Translator(lang)
            self.assertIn("16", tr("vin.err_length", count=16))
            for key in ("vin.err_empty", "vin.err_ioq", "vin.err_chars"):
                self.assertNotEqual(tr(key), key)


class WmiTests(unittest.TestCase):
    def test_make_from_wmi(self):
        self.assertEqual(V.make_for_vin(TOYOTA_VIN).key, "toyota")      # exact 3-character JTD
        self.assertEqual(V.make_for_vin(LEXUS_VIN).key, "lexus")        # exact 3-character JTH
        self.assertEqual(V.make_for_vin("JTMHV05J904123456").key, "toyota")   # Land Cruiser
        self.assertEqual(V.make_for_vin(NISSAN_VIN).key, "nissan")
        self.assertEqual(V.make_for_vin(SKODA_VIN).key, "skoda")        # no tile, still known
        self.assertIsNone(V.make_for_vin(UNKNOWN_VIN))
        self.assertIsNone(V.make_for_vin("JTDBR32E72012345"))           # not a VIN

    def test_families_match(self):
        cases = [("toyota", LEXUS_VIN), ("lexus", TOYOTA_VIN),
                 ("hyundai", KIA_VIN), ("kia", GENESIS_VIN), ("genesis", HYUNDAI_VIN),
                 ("nissan", INFINITI_VIN), ("infiniti", NISSAN_VIN),
                 ("volkswagen", AUDI_VIN), ("audi", PORSCHE_VIN), ("porsche", SKODA_VIN),
                 ("volkswagen", SEAT_VIN),
                 ("jeep", JEEP_VIN), ("dodge", JEEP_VIN), ("chrysler", JEEP_VIN), ("ram", JEEP_VIN)]
        for key, vin in cases:
            self.assertEqual(V.brand_check(vin, brand(key)), V.MATCH, (key, vin))

    def test_other_family_is_a_mismatch(self):
        cases = [("toyota", NISSAN_VIN), ("nissan", TOYOTA_VIN), ("hyundai", TOYOTA_VIN),
                 ("toyota", KIA_VIN), ("volkswagen", NISSAN_VIN), ("lexus", INFINITI_VIN),
                 ("ford", JEEP_VIN)]
        for key, vin in cases:
            self.assertEqual(V.brand_check(vin, brand(key)), V.MISMATCH, (key, vin))

    def test_unknown_wmi_and_generic(self):
        self.assertEqual(V.brand_check(UNKNOWN_VIN, brand("toyota")), V.UNKNOWN)
        self.assertIsNone(V.make_for_vin(UNLISTED_PREFIX_VIN))
        self.assertEqual(V.brand_check(UNLISTED_PREFIX_VIN, brand("nissan")), V.UNKNOWN)
        self.assertEqual(V.brand_check(UNKNOWN_VIN, brand("jac")), V.UNKNOWN)
        self.assertEqual(V.brand_check(NISSAN_VIN, None), V.NO_BRAND)      # Generic OBD2

    def test_detect_brand(self):
        for vin, key in ((TOYOTA_VIN, "toyota"), (LEXUS_VIN, "lexus"), (KIA_VIN, "kia"),
                         (AUDI_VIN, "audi"), (PORSCHE_VIN, "porsche")):
            self.assertEqual(V.detect_brand(vin).key, key)
        self.assertIsNone(V.detect_brand(None))
        self.assertIsNone(V.detect_brand("JTDBR32E72012345"))            # not a VIN
        self.assertIsNone(V.detect_brand(SKODA_VIN))                     # known, no tile
        # a listed WMI wins over another source's make
        self.assertEqual(V.detect_brand(TOYOTA_VIN, "NISSAN").key, "toyota")
        # not listed, or shared by several makes: the known make decides
        self.assertIsNone(V.detect_brand(UNKNOWN_VIN))
        self.assertEqual(V.detect_brand(UNKNOWN_VIN, "MERCEDES-BENZ").key, "mercedes")
        self.assertIsNone(V.detect_brand(UNKNOWN_VIN, "No such make"))
        self.assertIsNone(V.detect_brand(JEEP_VIN))
        self.assertEqual(V.detect_brand(JEEP_VIN, "JEEP").key, "jeep")
        self.assertEqual(V.detect_brand(JEEP_VIN, "RAM").key, "ram")
        self.assertIsNone(V.detect_brand(JEEP_VIN, "TOYOTA"))            # they disagree

    def test_requested_families(self):
        group = {make.key: make.group for make in bi.load_all_makes()}
        for keys in (("toyota", "lexus"), ("hyundai", "kia", "genesis"), ("nissan", "infiniti"),
                     ("volkswagen", "audi", "porsche", "skoda", "seat")):
            self.assertEqual(len({group[k] for k in keys}), 1, keys)
        self.assertNotEqual(group["toyota"], group["nissan"])

    def test_wmi_data_is_clean(self):
        makes = bi.load_all_makes()
        tiles = bi.load_brand_index()
        self.assertEqual(makes[:len(tiles)], tiles)
        self.assertNotIn("skoda", [t.key for t in tiles])      # no tile, only for the check
        seen = {}
        for make in makes:
            for wmi in make.wmi:
                self.assertNotIn(wmi, seen, f"{wmi}: {make.key} and {seen.get(wmi)}")
                seen[wmi] = make.key
        self.assertTrue(brand("toyota").wmi)

    def test_bad_wmi_data_is_refused(self):
        base = {"key": "a", "en": "A", "ar": "أ", "ready": False}
        for bad in (["JT"], ["JTI"], ["J"], ["JTDB"], "JT", [3]):
            with self.assertRaises(BrandDataError):
                bi.parse_makes({"brands": [dict(base, wmi=bad)]})
        twice = {"brands": [dict(base, wmi=["JT1"]), dict(base, key="b", wmi=["JT1"])]}
        with self.assertRaises(BrandDataError):
            bi.parse_makes(twice)
        ready_other = {"brands": [base], "other_makes": [dict(base, key="c", ready=True,
                                                              brand_file="x")]}
        with self.assertRaises(BrandDataError):
            bi.parse_makes(ready_other)

    def test_search_make_from_vin(self):
        from cardiag import websearch as ws
        self.assertEqual(ws.make_from_vin(NISSAN_VIN), "Nissan")
        self.assertIsNone(ws.make_from_vin(JEEP_VIN))      # shared WMI: make not known for sure


class StepViewTests(unittest.TestCase):
    toyota = property(lambda self: brand("toyota"))

    def test_not_connected(self):
        v = cf.step_view(False, TOYOTA_VIN, None, self.toyota)
        self.assertIsNone(v.vin)                        # the car VIN needs a connection
        self.assertFalse(v.can_continue)
        self.assertEqual(v.message_key, "connect.need_connection")

    def test_car_vin_that_matches(self):
        v = cf.step_view(True, TOYOTA_VIN, None, self.toyota)
        self.assertTrue(v.can_continue)
        self.assertEqual((v.check, v.source, v.make, v.year), (V.MATCH, "car", "Toyota", 2002))
        self.assertFalse(v.manual_allowed)

    def test_wrong_brand_blocks(self):
        v = cf.step_view(True, TOYOTA_VIN, None, brand("nissan"))
        self.assertFalse(v.can_continue)
        self.assertEqual((v.message_key, v.level), ("connect.wrong_brand", cf.ERROR))
        # a typed VIN cannot hide the car's own VIN
        v = cf.step_view(True, TOYOTA_VIN, NISSAN_VIN, brand("nissan"))
        self.assertEqual((v.vin, v.check, v.can_continue), (TOYOTA_VIN, V.MISMATCH, False))

    def test_no_vin_from_car(self):
        v = cf.step_view(True, None, None, self.toyota, vin_read=False)
        self.assertEqual(v.message_key, "connect.reading_vin")
        v = cf.step_view(True, None, None, self.toyota)
        self.assertEqual(v.message_key, "connect.no_vin")
        self.assertFalse(v.can_continue)
        self.assertTrue(v.manual_allowed)

    def test_vin_not_read_yet(self):
        # Connect does not read the VIN: the technician is asked to read it
        v = cf.step_view(True, None, None, brand("kia"), vin_tried=False)
        self.assertEqual(v.message_key, "connect.read_vin_next")
        self.assertFalse(v.can_continue)
        self.assertTrue(v.manual_allowed)
        v = cf.step_view(True, None, None, brand("kia"), vin_read=False, vin_tried=False)
        self.assertEqual(v.message_key, "connect.reading_vin")

    def test_typed_vin(self):
        v = cf.step_view(True, None, LEXUS_VIN, self.toyota)
        self.assertEqual((v.source, v.check, v.can_continue), ("manual", V.MATCH, True))
        v = cf.step_view(False, None, NISSAN_VIN, self.toyota)      # checked before connecting
        self.assertEqual(v.message_key, "connect.wrong_brand")
        v = cf.step_view(True, None, NISSAN_VIN, self.toyota)
        self.assertFalse(v.can_continue)

    def test_unknown_make_and_generic(self):
        v = cf.step_view(True, UNKNOWN_VIN, None, self.toyota)
        self.assertEqual((v.check, v.level, v.can_continue), (V.UNKNOWN, cf.WARN, True))
        self.assertIsNone(v.make)
        v = cf.step_view(True, NISSAN_VIN, None, None)
        self.assertEqual((v.check, v.message_key, v.can_continue),
                         (V.NO_BRAND, "connect.generic_ok", True))


class AutoStepViewTests(unittest.TestCase):
    def view(self, vin, choice, connected=True, **kw):
        return cf.step_view(connected, vin, None, choice, auto=True, **kw)

    def test_messages(self):
        for view, key, go in (
                (self.view(TOYOTA_VIN, brand("toyota")), "connect.auto_found", True),
                (self.view(UNKNOWN_VIN, brand("mazda")), "connect.auto_found", True),
                (self.view(UNKNOWN_VIN, None, looking=True), "connect.auto_looking", False),
                (self.view(UNKNOWN_VIN, None), "connect.auto_unknown", True),
                (self.view(None, None), "connect.no_vin", False),
                (self.view(None, None, connected=False), "connect.need_connection", False)):
            self.assertEqual((view.message_key, view.can_continue), (key, go))


class ConnectStepWindowTests(unittest.TestCase):
    """The real window, hidden, on the simulator (the only interface here)."""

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
        from cardiag.gui import app as app_mod
        self.app_mod = app_mod
        offline = patch.object(app_mod.App, "internet_check", staticmethod(lambda: False))
        offline.start()
        self.addCleanup(offline.stop)
        with patch.object(app_mod, "list_devices", return_value=[]):
            self.app = app_mod.App(self.root, {"language": "en"})
        self.root.update()

    def tearDown(self):
        self.app.on_close()
        self.wait(lambda: not self.root_alive(), fail=False)
        self.env.stop()
        self.tmp.cleanup()

    def root_alive(self):
        try:
            return bool(self.root.winfo_exists())
        except Exception:
            return False

    def wait(self, cond, timeout=10.0, fail=True):
        end = time.monotonic() + timeout
        while not cond():
            if time.monotonic() > end:
                if fail:
                    self.fail("timed out")
                return
            try:
                self.root.update()
            except Exception:
                return
            time.sleep(0.01)

    def choose(self, key):
        self.app.choose_brand(brand(key) if key else None)
        self.assertEqual(self.app.screen, "connect")

    def connect(self, read_vin=True):
        """Connect, then (as the technician does) click "Read VIN from car"."""
        self.app.connect()
        self.wait(lambda: self.app.obd is not None and not self.app.connecting)
        self.root.update()
        if read_vin:
            self.page().read_vin_btn.invoke()
            self.wait(lambda: not self.app.vin_reading)
            self.root.update()

    def test_connect_does_not_read_the_vin(self):
        self.choose("toyota")
        page, app = self.page(), self.app
        with patch.object(self.app_mod.ObdClient, "read_vin",
                          wraps=None, return_value=SIM_VIN) as read_vin:
            self.connect(read_vin=False)
            read_vin.assert_not_called()
            self.assertNotIn("vin", app.info)
            self.assertIsNone(page.view.vin)
            self.assertEqual(page.view.message_key, "connect.read_vin_next")
            self.assertEqual(page.fields["vin"].get(), "-")
            self.assertEqual(str(page.read_vin_btn["state"]), "normal")
            self.assertEqual(str(page.read_vin_btn["style"]), "Accent.TButton")
            self.assertEqual(str(page.continue_btn["state"]), "disabled")
            self.assertFalse(hasattr(page, "skip_btn"))          # no way on without a VIN
            self.assertEqual(str(page.vin_entry["state"]), "normal")  # or type it
            page.read_vin_btn.invoke()                           # the technician clicks
            self.wait(lambda: not app.vin_reading)
            self.root.update()
            read_vin.assert_called_once()
        self.assertEqual(page.view.vin, SIM_VIN)
        self.assertEqual(page.fields["vin"].get(), SIM_VIN)
        self.assertEqual(str(page.read_vin_btn["style"]), "TButton")
        self.assertEqual(str(page.continue_btn["state"]), "normal")

    def page(self):
        return self.app.connect_page

    def test_step_two_comes_after_the_brand(self):
        self.choose("toyota")
        page = self.page()
        self.assertEqual(str(page.continue_btn["state"]), "disabled")
        self.assertEqual(str(self.app.connect_btn["state"]), "normal")
        self.assertEqual(self.app.dev_combo.get(), self.app.T("device.simulator"))
        self.assertEqual(page.view.message_key, "connect.need_connection")

    def test_disconnect_turns_the_button_back_to_connect(self):
        self.choose("toyota")
        app = self.app
        self.connect()
        self.assertEqual(app.connect_btn.cget("text"), app.T("bar.disconnect"))
        self.assertEqual(str(app.dev_combo["state"]), "disabled")
        app.connect_btn.invoke()                               # Disconnect
        self.root.update()
        self.assertIsNone(app.obd)
        self.assertEqual(app.connect_btn.cget("text"), app.T("bar.connect"))
        self.assertEqual(str(app.connect_btn["state"]), "normal")
        self.assertEqual(str(app.dev_combo["state"]), "readonly")
        self.assertEqual(str(self.page().continue_btn["state"]), "disabled")
        self.connect()                                         # and it connects again
        self.assertEqual(app.connect_btn.cget("text"), app.T("bar.disconnect"))

    def test_connect_identify_and_continue(self):
        self.choose("toyota")
        self.connect()
        page = self.page()
        self.assertEqual(page.view.check, V.MATCH)
        self.assertEqual(page.fields["vin"].get(), SIM_VIN)
        self.assertEqual(page.fields["make"].get(), "Toyota")
        self.assertEqual(page.fields["year"].get(), "2002")
        # the warning light is read on Connect but shown on Auto scan, not here
        self.assertTrue(self.app.info["mil"].mil_on)
        self.assertNotIn("mil", page.fields)
        self.assertIn("12.", self.app.batt_var.get())
        self.assertEqual(str(page.continue_btn["state"]), "normal")
        self.assertEqual(self.app.dtcs, None)                   # nothing read on step 2
        obd = self.app.obd
        self.app.continue_to_main()
        self.assertEqual(self.app.screen, "main")
        self.assertIs(self.app.obd, obd)                        # connection kept open
        self.assertEqual(self.app.info_vars["interface"].get(), self.app.T("device.simulator"))
        self.assertIsNone(self.app.dtcs)                        # Quick Scan reads them
        self.assertFalse(self.app.quick_running)                 # only Fault Scan starts it
        self.app.quick_btn.invoke()
        self.assertTrue(self.app.quick_running)
        self.assertEqual(str(self.app.stop_btn["state"]), "normal")
        self.assertFalse(hasattr(self.app, "connect_page") and self.app.connect_page)
        self.wait(lambda: not self.app.quick_running)
        self.assertIsNotNone(self.app.dtcs)

    def test_model_and_engine_from_the_nhtsa_database(self):
        # the made-up vPIC file goes where the app looks: the settings folder
        vpic_fixture.build_db(self.tmp.name)
        self.choose(None)                                      # Generic OBD2
        page, app = self.page(), self.app
        vin = vpic_fixture.with_check_digit("ZZTA1CK40J0000001")
        page.vin_entry_var.set(vin)
        page.use_typed_vin()
        self.wait(lambda: app.ident_state == FOUND)
        self.root.update()
        self.assertEqual(page.fields["model"].get(), "Roadster")
        self.assertEqual(page.fields["year"].get(), "2018")
        engine = page.fields["engine"].get()
        for part in ("2.5L", app.tr("ident.cylinders", count=4), "ZZ25", app.tr("ident.hybrid")):
            self.assertIn(part, engine)
        self.assertEqual(page.fields["ident"].get(), app.T("ident.state_found"))
        self.assertIs(app.vehicle_ident(), app.ident)
        self.assertIn("Roadster", app._vehicle_line())

    def test_without_the_database_step_two_says_so(self):
        self.choose("toyota")
        self.connect()
        page, app = self.page(), self.app
        self.wait(lambda: app.ident_state == NO_DATABASE)
        self.root.update()
        self.assertEqual(page.fields["ident"].get(), app.T("ident.state_no_database"))
        self.assertEqual(page.fields["model"].get(), app.T("connect.unknown"))
        self.assertEqual(page.fields["year"].get(), "2002")    # still from the VIN
        self.assertIsNone(app.vehicle_ident())
        app.connect_btn.invoke()                                # Disconnect: no VIN
        self.root.update()
        for key in ("vin", "model", "engine", "ident"):
            self.assertEqual(page.fields[key].get(), "-", key)

    def test_technician_enters_model_and_engine(self):
        # no vPIC file: NHTSA cannot help, so the technician types the car
        self.choose("toyota")
        self.connect()
        page, app = self.page(), self.app
        self.wait(lambda: app.ident_state == NO_DATABASE)
        self.root.update()
        self.assertEqual(page.vehicle_btn.cget("text"), app.T("ident.choose"))
        self.assertEqual(str(page.vehicle_btn["state"]), "normal")
        vin = app.vehicle_vin()
        typed = VehicleIdent(vin=vin, source=SRC_TECH, make="Toyota", model="Camry",
                             year=2002, displacement_l="2.4", cylinders=4)
        with patch("cardiag.gui.app.ask_vehicle", return_value=(typed,)) as ask:
            page.vehicle_btn.invoke()
        self.assertEqual(ask.call_args.args[2], vin)
        self.assertEqual(ask.call_args.args[4], "Toyota")      # English, for NHTSA's lists
        self.root.update()
        self.assertEqual(page.fields["model"].get(), "Camry")
        self.assertIn("2.4L", page.fields["engine"].get())
        self.assertEqual(page.fields["ident"].get(), app.T("ident.state_tech"))
        self.assertEqual(page.vehicle_btn.cget("text"), app.T("ident.edit"))
        self.assertIn("Camry", app._vehicle_line())
        # cancel keeps it; saving an empty window removes it
        with patch("cardiag.gui.app.ask_vehicle", return_value=None):
            page.vehicle_btn.invoke()
        self.assertIs(app.vehicle_ident(), typed)
        with patch("cardiag.gui.app.ask_vehicle", return_value=(None,)):
            page.vehicle_btn.invoke()
        self.root.update()
        self.assertIsNone(app.vehicle_ident())
        self.assertEqual(page.fields["model"].get(), app.T("connect.unknown"))

    def test_technician_entry_is_for_this_session_only(self):
        self.choose("toyota")
        self.connect()
        app = self.app
        app.tech_ident = VehicleIdent(vin=app.vehicle_vin(), source=SRC_TECH, model="Camry")
        self.assertIsNotNone(app.vehicle_ident())
        app.connect_btn.invoke()                                # Disconnect: no VIN
        self.root.update()
        page = self.page()
        self.assertEqual(page.fields["model"].get(), "-")
        self.assertEqual(str(page.vehicle_btn["state"]), "disabled")
        app.go_home()
        self.wait(lambda: app.screen == "home")
        self.assertIsNone(app.tech_ident)

    def test_wrong_brand_cannot_continue(self):
        self.choose("nissan")
        self.connect()
        page = self.page()
        self.assertEqual(page.view.check, V.MISMATCH)
        self.assertEqual(str(page.continue_btn["state"]), "disabled")
        text = page.message["text"]
        self.assertIn("This car is not a Nissan. Go back and choose the right brand.", text)
        self.assertIn("Toyota", text)
        self.app.continue_to_main()
        self.assertEqual(self.app.screen, "connect")
        # typing another VIN is not possible while the car's VIN is known
        self.assertEqual(str(page.vin_entry["state"]), "disabled")

    def test_no_vin_means_typing_it(self):
        self.choose("toyota")
        with patch.object(self.app_mod.ObdClient, "read_vin", return_value=None):
            self.connect()
        page = self.page()
        self.assertEqual(page.view.message_key, "connect.no_vin")
        self.assertEqual(str(page.continue_btn["state"]), "disabled")
        self.app.continue_to_main()                             # no way on without a VIN
        self.assertEqual(self.app.screen, "connect")
        # a bad typed VIN shows why, and changes nothing
        page.vin_entry_var.set("JTDBR32E7O0123456")
        page.use_typed_vin()
        self.assertEqual(page.vin_hint_var.get(), self.app.T("vin.err_ioq"))
        self.assertIsNone(self.app.manual_vin)
        page.vin_entry_var.set("JN1AZ4EH5FM12345")
        page.use_typed_vin()
        self.assertEqual(page.vin_hint_var.get(), self.app.T("vin.err_length", count=16))
        # a typed Nissan VIN on a Toyota is refused too
        page.vin_entry_var.set(NISSAN_VIN)
        page.use_typed_vin()
        self.assertEqual(page.view.check, V.MISMATCH)
        self.assertEqual(str(page.continue_btn["state"]), "disabled")
        # a good typed VIN of the brand lets the technician go on
        page.vin_entry_var.set(LEXUS_VIN)
        page.use_typed_vin()
        self.assertEqual(str(page.continue_btn["state"]), "normal")

    def test_typed_vin_is_used_on_step_three(self):
        self.choose("toyota")
        with patch.object(self.app_mod.ObdClient, "read_vin", return_value=None):
            self.connect()
        page = self.page()
        page.vin_entry_var.set(" jthbk1gg5e2123456 ")
        page.use_typed_vin()
        self.assertEqual(self.app.manual_vin, LEXUS_VIN)
        self.assertEqual((page.view.check, page.fields["source"].get()),
                         (V.MATCH, self.app.T("connect.src_manual")))
        self.app.continue_to_main()
        self.assertEqual(self.app.screen, "main")
        self.assertEqual(self.app.vehicle_vin(), LEXUS_VIN)
        self.assertIn(LEXUS_VIN, self.app.info_vars["vin"].get())

    def test_read_vin_button(self):
        self.choose("toyota")
        with patch.object(self.app_mod.ObdClient, "read_vin", return_value=None):
            self.connect()
        self.assertIsNone(self.page().view.vin)
        self.app.read_vin()                                     # the simulator answers now
        self.wait(lambda: not self.app.vin_reading)
        self.assertEqual(self.page().view.vin, SIM_VIN)
        self.assertEqual(self.page().view.source, "car")

    def test_back_and_escape_between_steps(self):
        self.choose("toyota")
        self.connect()
        self.app.continue_to_main()
        self.wait(lambda: not self.app.quick_running)
        obd = self.app.obd
        self.app.start_live()
        self.wait(lambda: self.app.live_running)
        self.app._on_escape()                                  # step 3 -> step 2
        self.wait(lambda: self.app.screen == "connect")
        self.assertIs(self.app.obd, obd)                       # still connected
        self.assertFalse(self.app.live_running)
        self.assertEqual(self.page().view.check, V.MATCH)
        self.app.continue_to_main()                            # and back in again
        self.assertEqual(self.app.screen, "main")
        self.app.go_home()                                     # the main Back button
        self.wait(lambda: self.app.screen == "connect")
        bus = self.app.bus
        with patch.object(bus, "shutdown", wraps=bus.shutdown) as shutdown:
            self.app._on_escape()                              # step 2 -> brands
            self.wait(lambda: self.app.screen == "home")
        shutdown.assert_called_once()                          # disconnected cleanly
        self.assertIsNone(self.app.obd)
        self.assertIsNone(self.app.choice)

    def test_back_from_step_two_without_connection(self):
        self.choose("kia")
        self.app._on_escape()
        self.assertEqual(self.app.screen, "home")

    def test_back_is_refused_while_connecting(self):
        self.choose("toyota")
        self.app.connect()
        self.app._on_escape()
        self.assertEqual(self.app.screen, "connect")
        self.assertEqual(self.app.status_text, self.app.tr("connect.back_busy"))
        self.wait(lambda: not self.app.connecting)

    def test_generic_obd2_skips_the_brand_check(self):
        self.choose(None)
        self.connect()
        self.assertEqual(self.page().view.check, V.NO_BRAND)
        self.app.continue_to_main()
        self.assertEqual(self.app.screen, "main")

    # -------------------------------------------------------------- Auto Detect
    def auto_connect(self, vin=SIM_VIN):
        """The Auto Detect tile, Connect, then "Read VIN from car"."""
        if self.app.screen == "home":
            self.app.choose_auto()
        self.assertEqual(self.app.screen, "connect")
        with patch.object(self.app_mod.ObdClient, "read_vin", return_value=vin):
            self.connect()
            self.wait(lambda: self.app.ident_state != "pending")
        self.root.update()
        return self.page()

    def test_auto_detect_finds_the_brand(self):
        app = self.app
        self.root.deiconify()                        # the tiles are laid out when shown
        self.wait(lambda: app.home.auto_tile.winfo_ismapped())
        self.assertEqual(app.home.auto_tile.grid_info()["row"], 0)   # next to Generic OBD2
        self.assertEqual(app.home.auto_tile.grid_info()["column"], 1)
        app.home.auto_tile.event_generate("<Button-1>")
        self.root.update()
        self.root.withdraw()
        self.assertEqual(app.screen, "connect")
        self.assertFalse(app.connecting)             # Connect is the technician's click
        self.assertIn(app.tr("home.auto"), self.page().brand_var.get())
        # Connect only connects: reading the VIN is its own step
        with patch.object(self.app_mod.ObdClient, "read_vin",
                          side_effect=AssertionError("Connect must not read the VIN")):
            self.connect(read_vin=False)
        self.assertFalse(app.vin_reading)
        self.assertNotIn("vin", app.info)
        self.assertIsNone(app.choice)
        self.assertEqual(self.page().view.message_key, "connect.read_vin_next")
        self.assertEqual(str(self.page().continue_btn["state"]), "disabled")
        app.disconnect()
        self.root.update()
        page = self.auto_connect()
        self.assertEqual(app.choice.key, "toyota")
        self.assertIsNotNone(app.brand)                          # full support loaded
        self.assertEqual(page.view.message_key, "connect.auto_found")
        self.assertEqual(page.brand_var.get(), app.T("connect.brand", brand="Toyota"))
        app.continue_to_main()
        self.assertEqual(app.screen, "main")
        self.assertIsNotNone(app.brand)
        # back keeps the brand; the brand screen forgets it
        brand_data = app.brand
        app.go_connect()
        self.wait(lambda: app.screen == "connect")
        self.assertIs(app.brand, brand_data)
        app.go_home()
        self.wait(lambda: app.screen == "home")
        self.assertFalse(app.auto_detect)
        self.assertIsNone(app.choice)
        self.choose("nissan")
        self.connect()
        self.assertEqual(self.page().view.check, V.MISMATCH)     # a picked brand: as before

    def test_auto_detect_other_brand_and_unknown_car(self):
        app = self.app
        page = self.auto_connect(NISSAN_VIN)
        self.assertEqual(app.choice.key, "nissan")
        self.assertIsNone(app.brand)                             # OBD2 only for now
        app.disconnect()
        self.wait(lambda: app.obd is None)
        self.assertIsNone(app.choice)                            # the next car may differ
        with patch.object(self.app_mod.ObdClient, "read_vin", return_value=UNKNOWN_VIN):
            self.connect()
            self.wait(lambda: app.ident_state != "pending")
        self.root.update()
        self.assertIsNone(app.choice)
        self.assertEqual(page.view.message_key, "connect.auto_unknown")
        app.continue_to_main()                                   # generic OBD2
        self.assertEqual(app.screen, "main")
        self.assertEqual(app._brand_label(), app.tr("home.generic"))

    def test_auto_detect_without_a_vin_from_the_car(self):
        page = self.auto_connect(None)
        self.assertEqual(page.view.message_key, "connect.no_vin")
        page.vin_entry_var.set(KIA_VIN)
        page.use_typed_vin()
        self.assertEqual(self.app.choice.key, "kia")
        # a corrected VIN changes the brand, and drops another brand's results
        self.app.module_results = []
        page.vin_entry_var.set(LEXUS_VIN)
        page.use_typed_vin()
        self.assertEqual(self.app.choice.key, "lexus")
        self.assertIsNone(self.app.module_results)

    def test_arabic_step_two(self):
        self.choose("toyota")
        self.app.change_language("ar")
        self.assertEqual(self.app.screen, "connect")
        self.connect()
        page = self.page()
        self.assertTrue(self.app.rtl)
        self.assertEqual(page.view.check, V.MATCH)
        self.assertEqual(page.fields["make"].get(), self.app.U("تويوتا"))
        self.assertNotEqual(page.message["text"], self.app.tr("connect.brand_ok",
                                                              brand="تويوتا"))   # marks added


if __name__ == "__main__":
    unittest.main()
