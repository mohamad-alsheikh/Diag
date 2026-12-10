"""A tiny made-up vPIC dump, in the same text format as NHTSA's PostgreSQL
file, so the converter and the decoder can be tested without the real
database. All makes, models and VINs here are invented (WMI "ZZT").
"""

from __future__ import annotations

import os
import tempfile

from cardiag.vpic.convert import convert
from cardiag.vpic.decoder import check_digit

N = r"\N"
T0 = "2015-03-04 10:00:00"
T1 = "2016-05-06 10:00:00"

# table -> (columns, rows)
TABLES = {
    "element": ("id, name, code, lookuptable, description, isprivate, groupname, "
                "datatype, minallowedvalue, maxallowedvalue, isqs, decode, weight", [
        (5, "Body Class", "BodyClass", "BodyStyle", "x", "f", "Exterior/Body", "lookup", N, N, "t", "Pattern", 99),
        (9, "Engine Number of Cylinders", "EngineCylinders", N, "x", "f", "Engine", "int", N, N, "t", "Pattern", 88),
        (11, "Displacement (CC)", "DisplacementCC", N, "x", "f", "Engine", "decimal", N, N, "t", "Pattern", 98),
        (12, "Displacement (CI)", "DisplacementCI", N, "x", "f", "Engine", "decimal", N, N, "t", "Pattern", N),
        (13, "Displacement (L)", "DisplacementL", N, "x", "f", "Engine", "decimal", N, N, "t", "Pattern", N),
        (15, "Drive Type", "DriveType", "DriveType", "x", "f", "Mechanical/Drivetrain", "lookup", N, N, "t", "Pattern", N),
        (18, "Engine Model", "EngineModel", N, "x", "f", "Engine", "string", N, N, "t", "Pattern", 55),
        (24, "Fuel Type - Primary", "FuelTypePrimary", "FuelType", "x", "f", "Engine", "lookup", N, N, "t", "Pattern", 91),
        (26, "Make", "Make", "Make", "x", "f", "General", "lookup", N, N, "t", "WMI, Pattern", 99),
        (27, "Manufacturer Name", "Manufacturer", "Manufacturer", "x", "f", "General", "lookup", N, N, "t", "WMI", N),
        (28, "Model", "Model", "Model", "x", "f", "General", "lookup", N, N, "t", "Pattern", 99),
        (29, "Model Year", "ModelYear", N, "x", "f", "General", "int", N, N, "t", "WMI, Input", 99),
        (34, "Series", "Series", N, "x", "f", "General", "string", N, N, "t", "Pattern", 61),
        (38, "Trim", "Trim", N, "x", "f", "General", "string", N, N, "t", "Pattern", 61),
        (39, "Vehicle Type", "VehicleType", "VehicleType", "x", "f", "General", "lookup", N, N, "t", "WMI", 99),
        (75, "Plant Country", "PlantCountry", "Country", "x", "f", "General", "lookup", N, N, "t", "Pattern", 99),
        (96, "NCSA Body Type", "NCSABodyType", N, "x", "t", "Internal", "string", N, N, "t", "Pattern", N),
        (126, "Electrification Level", "ElectrificationLevel", "ElectrificationLevel", "x", "f", "Engine", "lookup", N, N, "t", "Pattern", N),
        (142, "Suggested VIN", "SuggestedVIN", N, "x", "f", N, "string", N, N, N, "Decoding", N),
        (143, "Error Code", "ErrorCode", "ErrorCode", "x", "f", N, "lookup", N, N, N, "Decoding", N),
        (144, "Possible Values", "PossibleValues", N, "x", "f", N, "string", N, N, N, "Decoding", N),
        (156, "Additional Error Text", "AdditionalErrorText", N, "x", "f", N, "string", N, N, N, "Decoding", N),
        (157, "Manufacturer Id", "ManufacturerId", N, "x", "f", N, "int", N, N, N, N, N),
        (191, "Error Text", "ErrorText", N, "x", "f", N, "string", N, N, N, "Decoding", N),
        (196, "Vehicle Descriptor", "VehicleDescriptor", N, "x", "f", N, "string", N, N, N, "Decoding", N),
    ]),
    "vehicletype": ("id, name, displayorder, formtype, description, includeinequipplant", [
        (2, "Passenger Car", N, N, N, "t"), (7, "Multipurpose Passenger Vehicle (MPV)", N, N, N, "t")]),
    "manufacturer": ("id, name", [(10, "TESTMOTOR CORPORATION")]),
    "make": ("id, name, createdon, updatedon", [(20, "TESTMAKE", T0, N)]),
    "model": ("id, name, createdon, updatedon", [(30, "Roadster", T0, N), (31, "Hauler", T0, N)]),
    "make_model": ("id, makeid, modelid, createdon, updatedon", [(1, 20, 30, T0, N), (2, 20, 31, T0, N)]),
    "bodystyle": ("id, name", [(1, "Sedan/Saloon"), (2, "Hatchback/Liftback/Notchback")]),
    "fueltype": ("id, name", [(4, "Gasoline")]),
    "drivetype": ("id, name", [(1, "4WD/4-Wheel Drive/4x4"), (2, "FWD/Front-Wheel Drive")]),
    "country": ("id, name, displayorder", [(6, "UNITED STATES (USA)", N)]),
    "electrificationlevel": ("id, name", [(2, "Strong HEV (Hybrid Electric Vehicle)")]),
    "wmi": ("id, wmi, manufacturerid, makeid, vehicletypeid, createdon, updatedon, countryid, "
            "publicavailabilitydate, trucktypeid, processedon, noncompliant, noncompliantsetbyovsc", [
        (1, "ZZT", 10, 20, 2, T0, N, 6, "2015-01-01 00:00:00", N, N, "f", "f"),
        # not public yet: must be treated as unknown
        (2, "ZZP", 10, 20, 2, T0, N, 6, "2099-01-01 00:00:00", N, N, "f", "f")]),
    "wmi_make": ("wmiid, makeid", [(1, 20), (2, 20)]),
    "vinschema": ("id, name, sourcewmi, createdon, updatedon, tobeqced", [
        (100, "Test 2015-2020", "ZZT", T0, N, "f"),
        (101, "Test waiting for QC", "ZZT", T0, N, "t")]),
    "wmi_vinschema": ("id, wmiid, vinschemaid, yearfrom, yearto, orgid", [
        (1, 1, 100, 2015, 2020, N), (2, 1, 101, 2015, 2020, N), (3, 2, 100, 2015, 2020, N)]),
    "pattern": ("id, vinschemaid, keys, elementid, attributeid, createdon, updatedon", [
        (1, 100, "A", 28, "30", T0, N),              # position 4: A = Roadster
        (2, 100, "B", 28, "31", T0, N),              # B = Hauler
        (3, 100, "*1", 5, "1", T0, N),               # position 5: 1 = sedan
        (4, 100, "*[2-3]", 5, "2", T0, N),           # 2 or 3 = hatchback
        (5, 100, "**C", 18, "ZZ25", T0, N),          # position 6: engine
        (6, 100, "***K", 34, "XLE", T0, N),          # position 7: series
        (7, 100, "****#", 9, "#", T0, N),            # position 8: cylinders
        (8, 100, "*****|*0", 75, "6", T0, N),        # position 11: plant
        (9, 101, "A", 38, "QC Trim", T1, N),         # not checked yet: hidden
        (10, 100, "A", 96, "private", T0, N),        # private element: hidden
        (11, 100, "B*D", 13, "1.6", T0, N),          # Hauler only: 1.6 L
        (12, 100, "B*E", 11, "1998", T0, N),         # Hauler only: 1998 cc
    ]),
    "enginemodel": ("id, name, description", [(40, "ZZ25", "test engine")]),
    "enginemodelpattern": ("id, enginemodelid, elementid, attributeid, createdon, updatedon", [
        (1, 40, 13, "2.5", T0, N), (2, 40, 24, "4", T0, N), (3, 40, 126, "2", T0, N)]),
    "conversion": ("id, fromelementid, toelementid, formula", [
        (7, 13, 12, "#x# / 0.016387064 "), (1, 11, 12, "#x# / 16.387064 "),
        (5, 12, 13, "#x# * 0.016387064 "), (2, 12, 11, "#x# * 16.387064 "),
        (3, 11, 13, "#x# / 1000."), (4, 13, 11, "#x# * 1000")]),
    "defaultvalue": ("id, elementid, vehicletypeid, defaultvalue, createdon, updatedon", [
        (1, 15, 7, "0", T0, N)]),
    "vehiclespecschema": ("id, makeid, createdon, updatedon, vehicletypeid, sourcedate, tobeqced", [
        (500, 20, T0, N, 2, N, "f")]),
    "vehiclespecschema_model": ("id, vehiclespecschemaid, modelid", [(1, 500, 30)]),
    "vehiclespecschema_year": ("id, vehiclespecschemaid, year", [(1, 500, 2018)]),
    "vspecschemapattern": ("id, schemaid", [(600, 500)]),
    "vehiclespecpattern": ("id, vspecschemapatternid, iskey, elementid, attributeid, createdon, updatedon", [
        (1, 600, "t", 5, "1", T0, N),               # for sedans ...
        (2, 600, "f", 15, "2", T0, N)]),            # ... the drive is FWD
    "vindescriptor": ("id, descriptor, modelyear, createdon, updatedon", [
        (1, "ZZTB1CK4*G0", 2019, T0, N)]),
    "vinexception": ("id, vin, checkdigit, createdon, updatedon", []),
    "errorcode": ("id, name, additionalerrortext, weight", [
        (0, "0 - VIN decoded clean. Check Digit (9th position) is correct", N, 0),
        (1, "1 - Check Digit (9th position) does not calculate properly", N, -5),
        (6, "6 - Incomplete VIN", N, -10),
        (7, "7 - Manufacturer is not registered with NHTSA", N, -10000),
        (8, "8 - No detailed data available currently", N, -1000),
        (11, "11 - Incorrect Model Year", N, -20),
        (12, "12 - Model Year Warning", N, -20),
        (14, "14 - Unable to provide information for some of the characters", N, -30),
        (400, "400 - Invalid Characters Present", N, -40)]),
}

FUNCTION = """CREATE FUNCTION vpic.felementattributevalue(elementid integer, attributeid character varying) RETURNS character varying
    LANGUAGE plpgsql
    AS $$
declare
\tv varchar(2000) = AttributeId;
begin
\tCASE ElementId
""" + "".join(
    "        WHEN %d THEN\n\t\t\tselect name from vpic.%s where cast(Id as character varying) = AttributeId into v;\n\t\t\treturn v;\n" % (e, t)
    for e, t in ((5, "BodyStyle"), (15, "DriveType"), (24, "FuelType"), (26, "Make"),
                 (27, "Manufacturer"), (28, "Model"), (39, "VehicleType"),
                 (75, "Country"), (126, "ElectrificationLevel"), (143, "ErrorCode"))) + """\tELSE
\t\treturn v;
    END CASE;
end;
$$;
"""


def dump_text(skip: tuple = ()) -> str:
    out = ["-- PostgreSQL database dump (made-up test data)\n", FUNCTION, "\n"]
    for table, (cols, rows) in TABLES.items():
        if table in skip:
            continue
        out.append("COPY vpic.%s (%s) FROM stdin;\n" % (table, cols))
        for row in rows:
            out.append("\t".join(str(v) for v in row) + "\n")
        out.append("\\.\n\n")
    return "".join(out)


def with_check_digit(vin: str) -> str:
    """Put the right check digit in position 9 of a made-up VIN."""
    vin = vin[:8] + "0" + vin[9:]
    return vin[:8] + check_digit(vin, True) + vin[9:]


def build_db(folder: str, skip: tuple = ()) -> str:
    """Write the dump and convert it; returns the SQLite path."""
    sql = os.path.join(folder, "vpic_test.sql")
    with open(sql, "w", encoding="utf-8", newline="\n") as f:
        f.write(dump_text(skip))
    out = os.path.join(folder, "vpic.sqlite")
    convert(sql, out)
    return out


class FixtureDb:
    """A temporary folder with the converted test database."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = build_db(self.tmp.name)
        return self

    def __exit__(self, *exc):
        self.tmp.cleanup()
