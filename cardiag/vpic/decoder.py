"""Decode a VIN offline with the vPIC SQLite file built by convert.py.

This is a port of NHTSA's `vpic.spvindecode` (and `spvindecode_core`,
`spvindecode_errorcode` and their helpers) from the PostgreSQL edition of
the vPIC standalone database. The steps, names and numbers follow that code
so it can be compared line by line. Where the PostgreSQL code differs from
what it plainly means to do, we follow the meaning (each place is marked
"PG:"); NHTSA's online decoder gives those results too.

Read-only: the file is opened read-only and nothing is ever written.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import default_db_path

# Element ids used by the decoder (vpic.element)
EL_BODY_CLASS = 5
EL_ENGINE_MODEL = 18
EL_MAKE = 26
EL_MANUFACTURER = 27
EL_MODEL = 28
EL_MODEL_YEAR = 29
EL_VEHICLE_TYPE = 39
EL_SUGGESTED_VIN = 142
EL_ERROR_CODE = 143
EL_POSSIBLE_VALUES = 144
EL_ADDITIONAL_ERROR = 156
EL_MANUFACTURER_ID = 157
EL_ERROR_TEXT = 191
EL_DESCRIPTOR = 196

# elements that may hold more than one value (not reduced to the best one)
MULTI_VALUE = {121, 129, 150, 154, 155, 114, 169, 186}
# body classes that mean an off-road vehicle, or an incomplete vehicle
OFF_ROAD_BODIES = {"69", "84", "86", "88", "97", "105", "113", "124", "126",
                   "127"}
INCOMPLETE_BODIES = {"65", "107", "70", "74", "63", "72", "112", "62", "64",
                     "76", "78", "71", "77", "67", "116", "75"}

VALID_CHARS = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"
YEAR_CHARS = "123456789ABCDEFGHJKLMNPRSTVWXY"

OFF_ROAD_NOTE = (" NOTE: Disregard if this is an off-road vehicle PIN, as "
                 "check digit calculation may not be accurate.")
CHECK_DIGIT_EXCEPTION_NOTE = (
    " NOTE: Check Digit Exception - The check digit was given an exception "
    "based on data from the OEM indicating an error on production.")
INCOMPLETE_NOTE = (
    " Incomplete Vehicle Warning - Please be advised that the vehicle may "
    "have been altered and may not be an accurate representation of the "
    "vehicle in its current condition. ")
YEAR_NOTE = (
    " The Model Year decoded for this VIN may be incorrect. If you know the "
    "Model year, please enter it and decode again to get more accurate "
    "information. ")

# The order of groups in NHTSA's output
GROUP_ORDER = [
    "", "General", "Exterior / Body", "Exterior / Dimension",
    "Exterior / Truck", "Exterior / Trailer", "Exterior / Wheel tire",
    "Exterior / Motorcycle", "Exterior / Bus", "Interior", "Interior / Seat",
    "Mechanical / Transmission", "Mechanical / Drivetrain",
    "Mechanical / Brake", "Mechanical / Battery",
    "Mechanical / Battery / Charger", "Engine", "Passive Safety System",
    "Passive Safety System / Air Bag Location", "Active Safety System",
    "Active Safety System / Maintaining Safe Distance",
    "Active Safety System / Forward Collision Prevention",
    "Active Safety System / Lane and Side Assist",
    "Active Safety System / Backing Up and Parking",
    "Active Safety System / 911 Notification",
    "Active Safety System / Lighting Technologies", "Internal"]


class VpicUnavailable(Exception):
    """The vPIC file is missing or not a vPIC database."""


@dataclass
class Item:
    """One decoded value (vpic."tblDecodingItem")."""
    seq: int
    created: str | None
    pattern_id: int | None
    keys: str | None
    vinschema_id: int | None
    wmi_id: int | None
    element_id: int
    attribute_id: str | None
    value: str | None
    source: str
    priority: int | None
    tobeqced: bool | None = None


@dataclass
class Field:
    element_id: int
    name: str
    code: str
    group: str
    value: str
    source: str


@dataclass
class VpicResult:
    vin: str
    fields: list[Field] = field(default_factory=list)
    error_codes: list[int] = field(default_factory=list)

    def value(self, code: str) -> str | None:
        """The value of one element by its code (e.g. "Model"); values of
        multi-value elements are joined with ", ". Empty or "Not Applicable"
        gives None."""
        vals = [f.value for f in self.fields
                if f.code == code and f.value not in ("", "Not Applicable")]
        return ", ".join(vals) if vals else None

    @property
    def decoded(self) -> bool:
        """True when NHTSA knows this car: at least the make or the model."""
        return bool(self.value("Make") or self.value("Model"))


# ---------------------------------------------------------------------------
# Small helpers (vpic.fVinWMI, fVinDescriptor, check digit, key matching)
# ---------------------------------------------------------------------------

def vin_wmi(vin: str) -> str:
    wmi = vin[:3] if len(vin) > 3 else vin
    if wmi[2:3] == "9" and len(vin) >= 14:
        wmi += vin[11:14]
    return wmi


def vin_descriptor(vin: str) -> str:
    v = (vin.strip() + "*" * 17)[:17]
    v = v[:8] + "*" + v[9:]
    return (v[:14] if v[2:3] == "9" else v[:11]).upper()


_CD_VALUES = {c: i for i, c in enumerate("0123456789")}
_CD_VALUES.update(zip("ABCDEFGH", range(1, 9)))
_CD_VALUES.update(zip("JKLMN", range(1, 6)))
_CD_VALUES.update({"P": 7, "R": 9})
_CD_VALUES.update(zip("STUVWXYZ", range(2, 10)))
_CD_WEIGHTS = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]
_DEFAULT_SET = set("ABCDEFGHJKLMNPRSTUVWXYZ0123456789,")  # PG: ',' slips in
_YEAR_SET = set("ABCDEFGHJKLMNPRSTVWXY123456789,")
_DIGITS = set("0123456789")


def check_digit(vin: str, car_mpv_lt: bool | None = None) -> str:
    """The VIN check digit (position 9), '?' when a character is not allowed
    where it is, '' when the VIN is not 17 characters. car_mpv_lt=None is
    vpic.fVINCheckDigit; True/False is fVINCheckDigit2."""
    if len(vin) != 17:
        return ""
    total = 0
    third_is_9 = vin[2] == "9"
    for i, c in enumerate(vin.upper(), start=1):
        if i == 10:
            allowed = _YEAR_SET
        elif car_mpv_lt is None and i in (13, 14):
            allowed = _DEFAULT_SET if third_is_9 else _DIGITS
        elif car_mpv_lt is not None and i == 13 and not third_is_9 \
                and car_mpv_lt:
            allowed = _DIGITS
        elif car_mpv_lt is not None and i == 14 and not third_is_9:
            allowed = _DIGITS
        elif i >= 15:
            allowed = _DIGITS
        else:
            allowed = _DEFAULT_SET
        if c not in allowed:
            return "?"
        total += _CD_VALUES.get(c, -1) * _CD_WEIGHTS[i - 1]
    rest = total % 11
    return "X" if rest == 10 else str(rest)


def _like_regex(keys: str) -> re.Pattern:
    """`x LIKE replace(keys, '*', '_') || '%'` as a regex."""
    out = []
    for c in keys:
        out.append("." if c in "*_" else ".*" if c == "%" else re.escape(c))
    return re.compile("".join(out), re.S)


def _wild_regex(keys: str) -> re.Pattern:
    """vpic.sqlwild_to_regex: '*' is any one character, [..] is a set."""
    out = []
    for c in keys:
        if c == "*":
            out.append(".")
        elif c in "[]":
            out.append(c)
        elif c in "|\\.^$+?{}()":
            out.append("\\" + c)
        else:
            out.append(c)
    return re.compile("".join(out).replace("1-A", "1A"))


_REGEX_CACHE: dict[tuple[str, str], re.Pattern | None] = {}


def key_matches(keys: str, text: str) -> bool:
    """Does a pattern's keys match the VIN keys (positions 4-8 | 10-17)?"""
    kind = "wild" if "[" in keys else "like"
    rx = _REGEX_CACHE.get((kind, keys), False)
    if rx is False:
        try:
            rx = _wild_regex(keys) if kind == "wild" else _like_regex(keys)
        except re.error:
            rx = None
        _REGEX_CACHE[(kind, keys)] = rx
    return rx is not None and rx.match(text) is not None


def _regex_chars(text: str) -> str:
    """vpic.fValidCharsInRegEx: the VIN characters a [..] set allows."""
    text = text.upper()
    if "-" not in text and "^" not in text:
        return text.replace("]", "").replace("[", "")
    try:
        rx = re.compile("^" + text + "$")
    except re.error:
        return ""
    return "".join(c for c in VALID_CHARS if rx.match(c))


def key_chars(keys: str) -> set[tuple[int, str]]:
    """vpic.fValidCharsInKey: (position in keys, allowed character)."""
    out: set[tuple[int, str]] = set()
    ind, inside, start = 0, False, 0
    for i, s in enumerate(keys):
        if s == "[" and not inside:
            inside, start = True, i
            continue
        if not inside:
            ind += 1
            if s == "#":
                out.update((ind, d) for d in "0123456789")
            elif s != "*":
                out.add((ind, s))
            continue
        if s == "]":
            ind += 1
            for c in _regex_chars(keys[start:i + 1]):
                if c not in "*|":
                    out.add((ind, c))
            inside, start = False, 0
    return out


def _sort(items: list, spec) -> list:
    """Sort like SQL ORDER BY: spec is [(key, descending)]. NULLs come last
    when ascending and first when descending, as in PostgreSQL."""
    items = list(items)
    for key, desc in reversed(spec):
        items.sort(key=lambda it, k=key: (k(it) is None,
                                          k(it) if k(it) is not None else 0),
                   reverse=desc)
    return items


def _year_from_code(vin: str) -> int | None:
    if len(vin) < 10:
        return None
    c = vin[9]
    if "A" <= c <= "H":
        return 2010 + ord(c) - ord("A")
    if "J" <= c <= "N":
        return 2010 + ord(c) - ord("A") - 1
    if c == "P":
        return 2023
    if "R" <= c <= "T":
        return 2010 + ord(c) - ord("A") - 3
    if "V" <= c <= "Y":
        return 2010 + ord(c) - ord("A") - 4
    if "1" <= c <= "9":
        return 2031 + ord(c) - ord("1")
    return None


def _num(text: str) -> Decimal:
    return Decimal(text.strip())


def _evaluate(formula: str) -> str:
    """The conversion formulas are 'a / b' or 'a * b' (cc, ci and litres).
    Anything else, or a value that is not a number, gives '0' like the
    exception branch of the SQL code."""
    m = re.fullmatch(r"\s*([-\d.]+)\s*([*/])\s*([-\d.]+)\s*", formula)
    if not m:
        return "0"
    try:
        a, b = _num(m.group(1)), _num(m.group(3))
        r = a * b if m.group(2) == "*" else a / b
    except (InvalidOperation, ZeroDivisionError):
        return "0"
    r = r.quantize(Decimal("0.0000000001")).normalize()
    return format(r, "f")


# ---------------------------------------------------------------------------
# The decoder
# ---------------------------------------------------------------------------

class VpicDecoder:
    """Opens the vPIC SQLite file read-only. Raise VpicUnavailable when it
    is missing or is not a vPIC file."""

    def __init__(self, path=None):
        self.path = Path(path) if path else default_db_path()
        if not self.path.is_file():
            raise VpicUnavailable(str(self.path))
        self.db = None
        try:
            self.db = sqlite3.connect(
                "file:%s?mode=ro" % self.path.as_posix(), uri=True,
                check_same_thread=False)
            self.db.execute("SELECT 1 FROM pattern LIMIT 1")
            self.meta = dict(self.db.execute("SELECT key, value FROM meta"))
            self._load_small_tables()
        except sqlite3.Error as e:
            if self.db is not None:
                self.db.close()
            raise VpicUnavailable(str(e)) from e

    def close(self) -> None:
        self.db.close()

    def _load_small_tables(self) -> None:
        q = self.db.execute
        self.elements = {r[0]: r for r in q(
            "SELECT id, name, code, lookuptable, isprivate, groupname, "
            "datatype, decode, weight FROM element")}
        self.element_lookup = dict(q("SELECT elementid, tbl FROM "
                                     "element_lookup"))
        self.conversions = q("SELECT id, fromelementid, toelementid, formula "
                             "FROM conversion ORDER BY id").fetchall()
        self.error_codes = {r[0]: r for r in q(
            "SELECT id, name, additionalerrortext, weight FROM errorcode")}

    # --- public -----------------------------------------------------------

    def decode(self, vin: str, year: int | None = None,
               now: datetime | None = None) -> VpicResult:
        """Decode one VIN (vpic.spvindecode). year is the model year when it
        is known from elsewhere (it may change the result)."""
        now = now or datetime.now()
        self._now = now.strftime("%Y-%m-%d %H:%M:%S")
        self._seq = 0
        vin = (vin or "").strip().upper()[:17]
        v_limit = now.year + 2
        passes: dict[int, tuple[list[Item], str]] = {}

        descriptor = vin_descriptor(vin)
        # PG: the SQL code works the descriptor out before it sets the VIN,
        # so this lookup never matches there; we use the VIN, as meant.
        row = self.db.execute("SELECT modelyear FROM vindescriptor WHERE "
                              "descriptor = ?", (descriptor,)).fetchone()
        dmy = row[0] if row else None
        my_source = "***X*|Y"
        if dmy is not None and 1980 <= dmy <= v_limit:
            e12 = year is not None and year != dmy
            passes[1] = self._core(1, dmy, vin, descriptor, True, e12)
        else:
            rmy = self._model_year(vin, v_limit)
            omy = None
            conclusive = True
            if rmy is not None and rmy < 0:
                omy = -rmy - 30
                rmy = -rmy
                conclusive = False
            if conclusive and rmy is not None:
                alt = None
                if 1980 <= rmy <= v_limit - 30:
                    alt = rmy + 30
                elif 1980 + 30 <= rmy <= v_limit:
                    alt = rmy - 30
                if alt is not None and alt != rmy:
                    if (self._schema_count(vin, rmy) == 0
                            and self._schema_count(vin, alt) > 0):
                        rmy = alt
            do3and4 = True
            if year is not None and 1980 <= year <= v_limit:
                if year == rmy or year == omy:
                    do3and4 = True
                else:
                    passes[2] = self._core(2, year, vin, str(year), True,
                                           True)
                    do3and4 = " 8 " in passes[2][1] and rmy is not None
            if do3and4:
                e12 = year is not None and rmy is not None and year != rmy
                passes[3] = self._core(3, rmy, vin, my_source, conclusive,
                                       e12)
                if omy is not None:
                    e12 = year is not None and year != omy
                    passes[4] = self._core(4, omy, vin, my_source,
                                           conclusive, e12)

        items = passes[self._best_pass(passes, year)][0]
        return self._output(vin, items)

    # --- spvindecode helpers ---------------------------------------------

    def _model_year(self, vin: str, v_limit: int) -> int | None:
        """vpic.fVinModelYear2: negative when not conclusive."""
        year = _year_from_code(vin)
        conclusive = False
        if year is not None:
            row = self.db.execute(
                "SELECT vehicletypeid, trucktypeid FROM wmi WHERE wmi = ?",
                (vin_wmi(vin),)).fetchone()
            vt, tt = row if row else (None, None)
            car_lt = vt in (2, 7) or (vt == 3 and tt == 1)
            p7 = vin[6:7]
            if car_lt and p7.isdigit():
                year -= 30
                conclusive = True
            if car_lt and "A" <= p7 <= "Z" and p7 != "":
                conclusive = True
            if year > v_limit:
                year -= 30
                conclusive = True
        if year is None:
            return None
        return year if conclusive else -year

    def _schema_count(self, vin: str, year: int) -> int:
        return self.db.execute(
            "SELECT count(*) FROM wmi_vinschema wvs JOIN wmi w ON "
            "wvs.wmiid = w.id JOIN vinschema vs ON vs.id = wvs.vinschemaid "
            "WHERE w.wmi = ? AND ? BETWEEN wvs.yearfrom AND "
            "coalesce(wvs.yearto, 2999)", (vin_wmi(vin), year)).fetchone()[0]

    def _best_pass(self, passes, year) -> int:
        scores = []
        for p, (items, _code) in passes.items():
            err = next((i.value for i in items
                        if i.element_id == EL_ERROR_CODE), None)
            err_value = self._error_value(err) if err is not None else None
            weights = {}
            for i in items:
                el = self.elements.get(i.element_id)
                if (i.value or "") != "" and el and el[8] is not None:
                    weights[i.element_id] = el[8]
            weight = sum(weights.values()) if weights else None
            patterns = sum(1 for i in items
                           if i.source in ("Pattern", "EngineModelPattern",
                                           "Formula Pattern")
                           and (i.value or "") not in ("", "Not Applicable"))
            my = next((i.value for i in items
                       if i.element_id == EL_MODEL_YEAR), None)
            my = int(my) + (10000 if year == int(my) else 0) if my else None
            scores.append((p, err_value, weight, patterns or None, my))
        best = _sort(scores, [(lambda s: s[1], True), (lambda s: s[2], True),
                              (lambda s: s[3], True), (lambda s: s[4], True)])
        return best[0][0]

    def _error_value(self, codes: str) -> int:
        ids = {c.strip() for c in codes.split(",")}
        return sum(r[3] or 0 for i, r in self.error_codes.items()
                   if str(i) in ids)

    def _output(self, vin: str, items: list[Item]) -> VpicResult:
        # PG: the SQL UPDATE ... FROM marks every row when one row is in a
        # schema waiting for checking; only those rows are meant.
        schemas = {i.vinschema_id for i in items if i.vinschema_id is not None
                   and (i.source or "").lower()[:7] in
                   ("pattern", "formula", "enginem", "convers")}
        qc = set()
        if schemas:
            qc = {r[0] for r in self.db.execute(
                "SELECT id FROM vinschema WHERE tobeqced = 1 AND id IN (%s)"
                % ",".join("?" * len(schemas)), sorted(schemas))}
        kept = []
        for i in items:
            if (i.vinschema_id in qc and (i.source or "").lower()[:7] in
                    ("pattern", "formula", "enginem", "convers")):
                i.tobeqced = True
            if i.tobeqced:
                continue
            if i.value == "XXX":
                i.value = self._attribute_value(i.element_id, i.attribute_id)
            kept.append(i)
        result = VpicResult(vin=vin)
        rows = []
        for i in kept:
            el = self.elements.get(i.element_id)
            if not el or not (el[7] or "") or el[4]:
                continue
            value = re.sub(r"[\t\r\n]", " ", i.value) if i.value else ""
            group = el[5] or ""
            rows.append((GROUP_ORDER.index(group) if group in GROUP_ORDER
                         else 99, el[0],
                         Field(el[0], el[1], el[2] or "", group, value,
                               i.source)))
            if i.element_id == EL_ERROR_CODE and i.value:
                result.error_codes = [int(c) for c in i.value.split(",")
                                      if c.strip().isdigit()]
        rows.sort(key=lambda r: (r[0], r[1]))
        result.fields = [r[2] for r in rows]
        return result

    def _attribute_value(self, element_id: int, attribute_id):
        """vpic.fElementAttributeValue: the name behind a lookup id."""
        tbl = self.element_lookup.get(element_id)
        if tbl is None:
            return attribute_id
        row = self.db.execute("SELECT name FROM lookup WHERE tbl = ? AND "
                              "id = ?", (tbl, attribute_id)).fetchone()
        return row[0] if row else None

    # --- spvindecode_core -------------------------------------------------

    def _item(self, items, **kw) -> Item:
        self._seq += 1
        item = Item(seq=self._seq, **kw)
        items.append(item)
        return item

    def _core(self, pass_: int, model_year, vin: str, my_source: str,
              conclusive: bool, error12: bool):
        q = self.db.execute
        now = self._now
        items: list[Item] = []
        code = ""
        wmi = vin_wmi(vin)
        descriptor = vin_descriptor(vin)
        keys = ""
        if len(vin) > 3:
            keys = vin[3:8]
            if len(vin) > 9:
                keys += "|" + vin[9:17]
        corrected_vin = ""
        error_bytes = ""
        unused = None
        additional = None
        model_id = None

        row = q("SELECT id FROM wmi WHERE wmi = ? AND "
                "publicavailabilitydate <= ? ORDER BY id", (wmi, now)
                ).fetchone()
        wmi_id = row[0] if row else None
        year_sql = ("(? IS NULL OR ? BETWEEN wvs.yearfrom AND "
                    "coalesce(wvs.yearto, 2999))")
        if wmi_id is None:
            code += " 7 "
        else:
            for r in q(
                    "SELECT p.id, p.keys, p.vinschemaid, wvs.wmiid, "
                    "p.elementid, p.attributeid, "
                    "coalesce(p.updatedon, p.createdon), wvs.yearfrom, "
                    "vs.tobeqced FROM pattern p "
                    "JOIN element e ON p.elementid = e.id "
                    "JOIN vinschema vs ON p.vinschemaid = vs.id "
                    "JOIN wmi_vinschema wvs ON vs.id = wvs.vinschemaid AND "
                    + year_sql +
                    " JOIN wmi w ON wvs.wmiid = w.id AND w.wmi = ? "
                    "WHERE p.elementid NOT IN (26, 27, 29, 39) "
                    "AND e.decode IS NOT NULL "
                    "AND coalesce(e.isprivate, 0) = 0 "
                    "AND w.publicavailabilitydate <= ? "
                    "AND coalesce(vs.tobeqced, 0) = 0 ORDER BY p.id",
                    (model_year, model_year, wmi, now)):
                if key_matches(r[1], keys):
                    self._item(items, created=r[6], pattern_id=r[0],
                               keys=r[1].upper(), vinschema_id=r[2],
                               wmi_id=r[3], element_id=r[4],
                               attribute_id=r[5], value="XXX",
                               source="Pattern", priority=r[7],
                               tobeqced=bool(r[8]) if r[8] is not None
                               else None)

            engine = _sort([i for i in items
                            if i.element_id == EL_ENGINE_MODEL],
                           [(lambda i: i.priority, True),
                            (lambda i: i.created, True),
                            (lambda i: i.seq, True)])
            if engine:
                e = engine[0]
                for r in q("SELECT p.elementid, p.attributeid, "
                           "coalesce(p.updatedon, p.createdon) "
                           "FROM enginemodel em JOIN enginemodelpattern p "
                           "ON em.id = p.enginemodelid JOIN element el ON "
                           "p.elementid = el.id WHERE lower(trim(em.name)) "
                           "= lower(trim(?)) ORDER BY p.id",
                           (e.attribute_id,)):
                    self._item(items, created=r[2], pattern_id=e.pattern_id,
                               keys=e.keys, vinschema_id=e.vinschema_id,
                               wmi_id=wmi_id, element_id=r[0],
                               attribute_id=r[1], value="XXX",
                               source="EngineModelPattern", priority=50)

            for r in q("SELECT w.id, coalesce(w.updatedon, w.createdon), "
                       "w.vehicletypeid FROM wmi w WHERE w.wmi = ? AND "
                       "w.publicavailabilitydate <= ? ORDER BY w.id",
                       (wmi, now)):
                name = self._lookup_name("vehicletype", r[2])
                if name is None:
                    continue
                self._item(items, created=r[1], pattern_id=None,
                           keys=wmi.upper(), vinschema_id=None, wmi_id=r[0],
                           element_id=EL_VEHICLE_TYPE,
                           attribute_id=str(r[2]), value=name.upper(),
                           source="VehType", priority=100)

            row = q("SELECT w.manufacturerid FROM wmi w WHERE w.wmi = ? AND "
                    "w.publicavailabilitydate <= ? ORDER BY w.id",
                    (wmi, now)).fetchone()
            mfr_id = mfr_name = None
            if row and row[0] is not None:
                name = self._lookup_name("manufacturer", row[0])
                if name is not None:
                    mfr_id, mfr_name = str(row[0]), name.upper()
            self._item(items, created=None, pattern_id=None,
                       keys=wmi.upper(), vinschema_id=None, wmi_id=wmi_id,
                       element_id=EL_MANUFACTURER, attribute_id=mfr_id,
                       value=mfr_name, source="Manu. Name", priority=100)
            self._item(items, created=None, pattern_id=None,
                       keys=wmi.upper(), vinschema_id=None, wmi_id=wmi_id,
                       element_id=EL_MANUFACTURER_ID, attribute_id=mfr_id,
                       value=mfr_id, source="Manu. Id", priority=100)
            if model_year is not None:
                self._item(items, created=None, pattern_id=None,
                           keys=my_source, vinschema_id=None, wmi_id=None,
                           element_id=EL_MODEL_YEAR,
                           attribute_id=str(model_year),
                           value=str(model_year), source="ModelYear",
                           priority=100)

            formula_keys = re.sub(r"[0-9]", "#", keys)
            for r in q("SELECT p.id, p.keys, p.vinschemaid, p.elementid, "
                       "p.attributeid, coalesce(p.updatedon, p.createdon) "
                       "FROM pattern p JOIN element e ON p.elementid = e.id "
                       "WHERE p.vinschemaid IN (SELECT wvs.vinschemaid FROM "
                       "wmi w JOIN wmi_vinschema wvs ON w.id = wvs.wmiid "
                       "WHERE w.wmi = ? AND " + year_sql + ") "
                       "AND instr(p.keys, '#') > 0 "
                       "AND p.elementid NOT IN (26, 27, 29, 39) "
                       "ORDER BY p.id", (wmi, model_year, model_year)):
                pkeys = r[1]
                if "[" in pkeys:
                    match = _like_regex(pkeys).match(formula_keys)
                else:
                    match = key_matches(pkeys, formula_keys)
                if not match:
                    continue
                a, b = pkeys.index("#"), pkeys.rindex("#")
                self._item(items, created=r[5], pattern_id=r[0], keys=pkeys,
                           vinschema_id=r[2], wmi_id=None, element_id=r[3],
                           attribute_id=r[4], value=keys[a:b + 1],
                           source="Formula Pattern", priority=100)

            items = self._keep_best(items)

            model = next((i for i in items if i.element_id == EL_MODEL),
                         None)
            model_id = model.attribute_id if model else None
            if model_id is not None:
                try:
                    mid = int(model_id)
                except ValueError:
                    mid = None
                for r in q("SELECT mm.makeid FROM make_model mm WHERE "
                           "mm.modelid = ? ORDER BY mm.id", (mid,)):
                    name = self._lookup_name("make", r[0])
                    if name is None:
                        continue
                    self._item(items, created=None,
                               pattern_id=model.pattern_id, keys=model.keys,
                               vinschema_id=model.vinschema_id, wmi_id=None,
                               element_id=EL_MAKE, attribute_id=str(r[0]),
                               value=name.upper(), source="pattern - model",
                               priority=1000)
            else:
                makes = q("SELECT w.id, coalesce(w.updatedon, w.createdon), "
                          "wm.makeid FROM wmi w JOIN wmi_make wm ON "
                          "wm.wmiid = w.id WHERE w.wmi = ? AND "
                          "w.publicavailabilitydate <= ?", (wmi, now)
                          ).fetchall()
                makes = [m for m in makes
                         if self._lookup_name("make", m[2]) is not None]
                if len(makes) == 1:
                    m = makes[0]
                    self._item(items, created=m[1], pattern_id=None,
                               keys=wmi, vinschema_id=None, wmi_id=m[0],
                               element_id=EL_MAKE, attribute_id=str(m[2]),
                               value=self._lookup_name("make", m[2]).upper(),
                               source="Make", priority=-100)

            self._conversions(items)

            vt_item = next((i for i in items
                            if i.element_id == EL_VEHICLE_TYPE), None)
            self._vehicle_specs(items, wmi, vt_item, model_id, model_year)

            if not any(i.pattern_id is not None for i in items):
                code += " 8 "
            else:
                code, corrected_vin, error_bytes, unused = self._error_code(
                    vin, model_year, items)

        if any(i.element_id == EL_BODY_CLASS and i.attribute_id == "64"
               for i in items):
            code += " 9 "
        off_road = any(i.element_id == EL_BODY_CLASS
                       and i.attribute_id in OFF_ROAD_BODIES for i in items)
        if off_road:
            code += " 10 "
        if model_year is None:
            code += " 11 "
        vehicle_type = next((i.attribute_id for i in items
                             if i.element_id == EL_VEHICLE_TYPE), None)
        cd_exception = q("SELECT 1 FROM vinexception WHERE vin = ? AND "
                         "checkdigit = 1", (vin,)).fetchone() is not None

        car_mpv_lt = False
        if vin[2:3] == "9":
            start_pos = 15
        else:
            row = q("SELECT vehicletypeid, trucktypeid FROM wmi WHERE "
                    "wmi = ? ORDER BY id", (wmi,)).fetchone()
            vt, tt = row if row else (None, None)
            if vt in (2, 7) or (vt == 3 and tt == 1):
                start_pos, car_mpv_lt = 13, True
            else:
                start_pos = 14
        invalid = []
        early = set(VALID_CHARS) | {"*"}
        for j, ch in enumerate(vin, start=1):
            if j == 9 and (off_road or cd_exception):
                continue
            bad = ((j != 9 and j < start_pos and ch not in early)
                   or (j != 9 and j >= start_pos and ch not in "0123456789*")
                   or (j == 9 and ch not in "0123456789X*")
                   or (j == 10 and ch not in YEAR_CHARS))
            if bad:
                if corrected_vin == "":
                    corrected_vin = vin
                invalid.append("%d:%s" % (j, ch))
                corrected_vin = (corrected_vin[:j - 1] + "!"
                                 + corrected_vin[j:])
        if invalid:
            code += " 400 "
        if error12:
            code += " 12 "

        if vehicle_type is not None:
            have = {i.element_id for i in items}
            seen = set()
            for r in q("SELECT dv.elementid, dv.defaultvalue, "
                       "coalesce(dv.updatedon, dv.createdon), e.datatype "
                       "FROM defaultvalue dv JOIN element e ON "
                       "dv.elementid = e.id WHERE dv.vehicletypeid = ? AND "
                       "dv.defaultvalue IS NOT NULL ORDER BY dv.id",
                       (int(vehicle_type),)):
                if r[0] in have or (r[0], r[1], r[2]) in seen:
                    continue
                seen.add((r[0], r[1], r[2]))
                value = ("Not Applicable" if r[3] == "lookup" and r[1] == "0"
                         else "XXX")
                self._item(items, created=r[2], pattern_id=None, keys=None,
                           vinschema_id=None, wmi_id=None, element_id=r[0],
                           attribute_id=r[1], value=value, source="Default",
                           priority=10)

        if len(vin) < 17:
            code += " 6 "
        else:
            if vin[8] != check_digit(vin, car_mpv_lt) and not cd_exception:
                code += " 1 "

        errors = code.replace(" 9 ", "").replace(" 10 ", "")
        errors = errors.replace(" 12 ", "").strip()
        if errors in ("", "14"):
            code = " 0 " + code
        if " 0 " in code and not any(i.element_id == EL_MODEL for i in items):
            code += " 14 "

        if " 4 " in code:
            additional = self.error_codes.get(4, (0, "", "", 0))[2] or ""
        if " 5 " in code:
            additional = self.error_codes.get(5, (0, "", "", 0))[2] or ""
        if " 14 " in code:
            additional = (None if unused is None else
                          ((additional or "") + " Unused position(s): "
                           + unused + ". ").strip()[:500])
        if " 400 " in code:
            additional = ((additional or "") + " Invalid character(s): "
                          + ", ".join(invalid) + ". ").strip()[:500]
        if vehicle_type == "10" or any(
                i.element_id == EL_BODY_CLASS
                and i.attribute_id in INCOMPLETE_BODIES for i in items):
            additional = self._append(additional, INCOMPLETE_NOTE)
        if not conclusive:
            additional = self._append(additional, YEAR_NOTE)

        found = sorted(i for i in self.error_codes
                       if " %d " % i in code)
        messages = []
        for i in found:
            name = self.error_codes[i][1] or ""
            if off_road and i == 1:
                name += OFF_ROAD_NOTE
            elif cd_exception and i == 0:
                name += CHECK_DIGIT_EXCEPTION_NOTE
            messages.append(name.strip())
        error_text = "; ".join(messages)[:500] if messages else None
        error_ids = ",".join(str(i) for i in found) if found else None

        for el, val in ((EL_SUGGESTED_VIN, corrected_vin),
                        (EL_ERROR_CODE, error_ids),
                        (EL_ERROR_TEXT, error_text),
                        (EL_POSSIBLE_VALUES, error_bytes),
                        (EL_ADDITIONAL_ERROR, additional),
                        (EL_DESCRIPTOR, descriptor)):
            self._item(items, created=None, pattern_id=None, keys="",
                       vinschema_id=None, wmi_id=None, element_id=el,
                       attribute_id=val, value=val, source="Corrections",
                       priority=999)
        return items, code

    @staticmethod
    def _append(text, note):
        return ((text or "") + note).strip()[:500]

    def _lookup_name(self, tbl: str, id_) -> str | None:
        row = self.db.execute("SELECT name FROM lookup WHERE tbl = ? AND "
                              "id = ?", (tbl, str(id_))).fetchone()
        return row[0] if row else None

    @staticmethod
    def _keep_best(items: list[Item]) -> list[Item]:
        """Keep the best value of each element (the RANK() delete)."""
        best: dict[int, Item] = {}
        order = _sort([i for i in items if i.element_id not in MULTI_VALUE],
                      [(lambda i: i.priority, True),
                       (lambda i: i.created, True),
                       (lambda i: len((i.keys or "").replace("*", "")),
                        False),
                       (lambda i: (i.keys or "").replace("[", "")
                        .replace("]", ""), False),
                       (lambda i: i.seq, False)])
        for i in order:
            best.setdefault(i.element_id, i)
        keep = {id(i) for i in best.values()}
        return [i for i in items
                if i.element_id in MULTI_VALUE or id(i) in keep]

    def _conversions(self, items: list[Item]) -> None:
        by_from: dict[int, list] = {}
        for c in self.conversions:
            if c[2] in self.elements:
                by_from.setdefault(c[1], []).append(c)
        rows = []
        for i in items:
            for c in by_from.get(i.element_id, []):
                rows.append((i, c))
        rows = _sort(rows, [(lambda r: r[0].priority, True),
                            (lambda r: r[0].created, True),
                            (lambda r: r[1][0], False)])
        for i, c in rows:
            to = c[2]
            if any(x.element_id == to for x in items):
                continue
            formula = c[3].replace("#x#", i.attribute_id or "")
            result = _evaluate(formula)
            self._item(items, created=None, pattern_id=i.pattern_id,
                       keys=i.keys, vinschema_id=i.vinschema_id,
                       wmi_id=i.wmi_id, element_id=to, attribute_id=result,
                       value=result,
                       source=("Conversion %d: %s" % (c[0], formula))[:50],
                       priority=100)

    def _vehicle_specs(self, items, wmi, vt_item, model_id, model_year):
        """Values from the vehicle spec schemas (by make, model, year)."""
        if vt_item is None or model_id is None:
            return
        q = self.db.execute
        try:
            vt, mid = int(vt_item.attribute_id), int(model_id)
        except (TypeError, ValueError):
            return
        cand = q("SELECT DISTINCT sp.id, s.tobeqced FROM vehiclespecschema s "
                 "JOIN vspecschemapattern sp ON s.id = sp.schemaid "
                 "JOIN vehiclespecpattern p ON sp.id = p.vspecschemapatternid "
                 "JOIN vehiclespecschema_model vssm ON "
                 "vssm.vehiclespecschemaid = s.id "
                 "LEFT JOIN vehiclespecschema_year vssy ON "
                 "vssy.vehiclespecschemaid = s.id "
                 "JOIN wmi_make wm ON wm.makeid = s.makeid "
                 "JOIN wmi ON wmi.id = wm.wmiid "
                 "WHERE wmi.wmi = ? AND s.vehicletypeid = ? AND "
                 "vssm.modelid = ? AND (vssy.year = ? OR vssy.id IS NULL) "
                 "AND p.iskey = 1 AND coalesce(s.tobeqced, 0) = 0",
                 (wmi, vt, mid, model_year)).fetchall()
        qced = {}
        for pid, tq in cand:
            qced.setdefault(pid, tq)
        if not qced:
            return
        keep = []
        for pid in sorted(qced):
            total, matched = 0, set()
            for el, attr in q("SELECT elementid, attributeid FROM "
                              "vehiclespecpattern WHERE "
                              "vspecschemapatternid = ? AND iskey = 1",
                              (pid,)):
                hits = [i.seq for i in items if i.element_id == el
                        and i.attribute_id is not None and attr is not None
                        and i.attribute_id.lower() == attr.lower()]
                total += max(1, len(hits))
                matched.update(hits)
            if total == len(matched):
                keep.append(pid)
        if not keep:
            return
        skip = {i.element_id for i in items} - {1, 114, 121, 129, 150, 154,
                                                155, 169, 186}
        rows = {}
        for r in q("SELECT vsp.vspecschemapatternid, vsvp.schemaid, "
                   "vsp.elementid, vsp.attributeid, "
                   "coalesce(vsp.updatedon, vsp.createdon) "
                   "FROM vehiclespecpattern vsp JOIN vspecschemapattern vsvp "
                   "ON vsvp.id = vsp.vspecschemapatternid "
                   "WHERE vsp.iskey = 0 AND vsp.vspecschemapatternid IN (%s) "
                   "ORDER BY vsp.id" % ",".join("?" * len(keep)), keep):
            if r[2] in skip:
                continue
            rows.setdefault((r[1], r[0], r[2], r[3], r[4]), r)
        best: dict[int, tuple] = {}
        for r in _sort(list(rows.values()), [(lambda r: r[4], True)]):
            best.setdefault(r[2], r)
        for r in sorted(best.values(), key=lambda r: r[2]):
            tq = qced.get(r[0])
            self._item(items, created=r[4], pattern_id=r[0], keys="",
                       vinschema_id=r[1], wmi_id=None, element_id=r[2],
                       attribute_id=r[3], value="XXX",
                       source="Vehicle Specs", priority=-100,
                       tobeqced=bool(tq) if tq is not None else None)

    # --- spvindecode_errorcode -------------------------------------------

    def _error_code(self, vin, model_year, items):
        wmi = vin_wmi(vin)
        vin = vin.strip()
        if len(wmi) < 3:
            return " 6 ", "", "", None
        valid: set[tuple[int, str]] = set()
        if model_year is not None:
            for (k,) in self.db.execute(
                    "SELECT DISTINCT p.keys FROM wmi w JOIN wmi_vinschema wvs "
                    "ON w.id = wvs.wmiid JOIN vinschema vs ON "
                    "wvs.vinschemaid = vs.id JOIN pattern p ON "
                    "vs.id = p.vinschemaid WHERE w.wmi = ? AND ? BETWEEN "
                    "wvs.yearfrom AND coalesce(wvs.yearto, 2999)",
                    (wmi, model_year)):
                valid.update((p + 3, c) for p, c in key_chars(k))
        by_pos: dict[int, list[str]] = {}
        for p, c in valid:
            by_pos.setdefault(p, []).append(c)
        for p in by_pos:
            by_pos[p].sort(key=lambda c: (c != "_", c))

        code, corrected_vin, error_bytes = "", "", ""
        n = 11 if len(wmi) == 6 else 14
        corrected, replacements = "", ""
        errors, last_pos, last_repl = 0, 0, ""
        i = 3
        while i < n and i < len(vin):
            i += 1
            c = vin[i - 1]
            if i in (9, 10):
                r = c
            else:
                chars = by_pos.get(i, [])
                if chars and c not in chars:
                    r = "!"
                    x = "".join(chars)
                    replacements += "(%d:%s)" % (i, x)
                    errors += 1
                    last_pos, last_repl = i, x
                else:
                    r = c
            corrected += r
        if len(wmi) == 3:
            corrected = wmi + corrected
        else:
            corrected = wmi[:3] + corrected + wmi[-3:]
        if len(vin) > len(corrected):
            corrected += vin[len(corrected):len(corrected) + 3]

        if errors == 1:
            if len(last_repl) == 1:
                corrected = (vin[:last_pos - 1] + last_repl
                             + vin[last_pos:17])
                code += " 2 "
                corrected_vin, error_bytes = corrected, replacements
            else:
                good, new_repl, corrected1 = 0, "", ""
                for c in last_repl:
                    tmp = vin[:last_pos - 1] + c + vin[last_pos:17]
                    if tmp[8:9] == check_digit(tmp):
                        good += 1
                        new_repl += c
                        corrected1 = tmp
                if good == 1:
                    code += " 3 "
                    corrected_vin = corrected1
                    error_bytes = "(%d:%s)" % (last_pos, new_repl)
                else:
                    code += " 4 "
                    corrected_vin = corrected
                    error_bytes = "(%d:%s)" % (last_pos, last_repl)
        if errors > 1:
            code += " 5 "
            corrected_vin, error_bytes = corrected, replacements

        used: set[tuple[int, str]] = set()
        for it in items:
            if it.keys and "pattern" in (it.source or "").lower():
                used.update(pc for pc in key_chars(it.keys) if pc[1] != "|")
        unused_pos = []
        ubound = min(11, len(vin))
        i = 3
        while i < ubound:
            i += 1
            if i not in (4, 5, 6, 7, 8, 11):
                continue
            if (i - 3, vin[i - 1]) not in used:
                unused_pos.append(str(i))
        unused = None
        if unused_pos:
            code += " 14 "
            unused = ",".join(unused_pos)
        return code, corrected_vin, error_bytes, unused
