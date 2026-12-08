"""Lists of models and engines from NHTSA's vPIC file, for the window where
the technician picks the car by hand (when the VIN is not in NHTSA's data,
for example a European or Gulf car).

NHTSA has no "list of engines per model". What it has are VIN patterns: in
one VIN schema, "position 4-5 = GJ" means C-Class and "positions 4-7 = GJ4H"
mean 1.8 L, 4 cylinders. An engine belongs to a model when both patterns can
match the same VIN. That is what `engines_for` works out. The lists are a
help for the technician, not a decode: the technician picks or types the
values, and the app marks them as entered by the technician.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import default_db_path
from .decoder import key_chars

EL_CYLINDERS = 9
EL_DISPLACEMENT_CC = 11
EL_DISPLACEMENT_L = 13
EL_ENGINE_MODEL = 18
EL_FUEL = 24
EL_MAKE = 26
EL_MODEL = 28
EL_ELECTRIFICATION = 126
# NHTSA vehicle types the tool is for: passenger car, truck, MPV
CAR_TYPES = (2, 3, 7)
ENGINE_ELEMENTS = (EL_CYLINDERS, EL_DISPLACEMENT_CC, EL_DISPLACEMENT_L,
                   EL_ENGINE_MODEL, EL_FUEL, EL_ELECTRIFICATION)


@dataclass(frozen=True)
class EngineOption:
    displacement_l: str | None = None   # "1.8"
    cylinders: int | None = None
    engine_model: str | None = None
    fuel: str | None = None             # NHTSA's name, e.g. "Gasoline"
    electrification: str | None = None

    def fields(self) -> tuple:
        return (self.displacement_l, self.cylinders, self.engine_model,
                self.fuel, self.electrification)


def litres(text) -> str | None:
    """'2' -> '2.0', '1.598' -> '1.6', '1798' (cc) is not litres: None."""
    try:
        value = Decimal(str(text).strip())
    except (InvalidOperation, ValueError):
        return None
    if value <= 0 or value > 20:
        return None
    return "%.1f" % value


def _keys_compatible(a: str, b: str) -> bool:
    """Can one VIN match both keys? Each position both keys fix must allow
    a common character."""
    pa, pb = _positions(a), _positions(b)
    return all(pa[p] & pb[p] for p in pa.keys() & pb.keys())


def _positions(keys: str) -> dict[int, set[str]]:
    out: dict[int, set[str]] = {}
    for pos, char in key_chars(keys):
        out.setdefault(pos, set()).add(char)
    return out


class VpicCatalog:
    """Read-only lists from the vPIC SQLite file. Raises sqlite3.Error or
    FileNotFoundError when the file is missing or broken."""

    def __init__(self, path=None):
        self.path = Path(path) if path else default_db_path()
        if not self.path.is_file():
            raise FileNotFoundError(str(self.path))
        self.db = sqlite3.connect("file:%s?mode=ro" % self.path.as_posix(),
                                  uri=True, check_same_thread=False)
        try:
            self.db.execute("SELECT 1 FROM pattern LIMIT 1")
        except sqlite3.Error:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    def _name(self, tbl: str, id_) -> str | None:
        row = self.db.execute("SELECT name FROM lookup WHERE tbl = ? AND "
                              "id = ?", (tbl, str(id_))).fetchone()
        return row[0] if row else None

    def _make_ids(self, make: str) -> list[str]:
        return [r[0] for r in self.db.execute(
            "SELECT id FROM lookup WHERE tbl = 'make' AND "
            "upper(name) = upper(?)", (make.strip(),))]

    def _schemas(self, make: str, year: int | None) -> list[int]:
        ids = self._make_ids(make)
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        sql = ("SELECT DISTINCT wv.vinschemaid FROM wmi_make wm "
               "JOIN wmi_vinschema wv ON wv.wmiid = wm.wmiid "
               "JOIN vinschema vs ON vs.id = wv.vinschemaid "
               "JOIN wmi w ON w.id = wm.wmiid "
               "WHERE wm.makeid IN (%s) AND coalesce(vs.tobeqced, 0) = 0 "
               "AND w.vehicletypeid IN (%s)"
               % (marks, ",".join(str(t) for t in CAR_TYPES)))
        args: list = [int(i) for i in ids]
        if year:
            sql += (" AND coalesce(wv.yearfrom, 0) <= ? AND "
                    "(wv.yearto IS NULL OR wv.yearto >= ?)")
            args += [year, year]
        return [r[0] for r in self.db.execute(sql, args)]

    def _make_models(self, make: str) -> set[str] | None:
        """Model ids NHTSA links to the make (make_model), or None when it
        links none. A factory can build cars for two makes (Toyota 86 and
        Subaru BRZ share one), so the schema alone is not enough."""
        ids = self._make_ids(make)
        if not ids:
            return None
        rows = self.db.execute(
            "SELECT modelid FROM make_model WHERE makeid IN (%s)"
            % ",".join("?" * len(ids)), [int(i) for i in ids])
        found = {str(r[0]) for r in rows}
        return found or None

    def models_for(self, make: str, year: int | None = None) -> list[str]:
        """The make's model names NHTSA has for that year, sorted."""
        schemas = self._schemas(make, year)
        if not schemas:
            return []
        own = self._make_models(make)
        marks = ",".join("?" * len(schemas))
        rows = self.db.execute(
            "SELECT DISTINCT l.id, l.name FROM pattern p JOIN lookup l "
            "ON l.tbl = 'model' AND l.id = p.attributeid "
            "WHERE p.elementid = ? AND p.vinschemaid IN (%s)" % marks,
            [EL_MODEL] + schemas)
        return sorted({name for id_, name in rows
                       if name and (own is None or id_ in own)},
                      key=str.casefold)

    def engines_for(self, make: str, model: str,
                    year: int | None = None) -> list[EngineOption]:
        """The engines NHTSA lists for that model, smallest first."""
        model_ids = [r[0] for r in self.db.execute(
            "SELECT id FROM lookup WHERE tbl = 'model' AND "
            "upper(name) = upper(?)", (model.strip(),))]
        own = self._make_models(make)
        if own is not None:
            model_ids = [i for i in model_ids if i in own]
        schemas = self._schemas(make, year)
        if not model_ids or not schemas:
            return []
        options: set[EngineOption] = set()
        for schema in schemas:
            model_keys = [r[0] for r in self.db.execute(
                "SELECT keys FROM pattern WHERE vinschemaid = ? AND "
                "elementid = ? AND attributeid IN (%s)"
                % ",".join("?" * len(model_ids)),
                [schema, EL_MODEL] + model_ids)]
            if not model_keys:
                continue
            groups: dict[str, dict[int, str]] = {}
            for keys, element, value in self.db.execute(
                    "SELECT keys, elementid, attributeid FROM pattern WHERE "
                    "vinschemaid = ? AND elementid IN (%s) ORDER BY id"
                    % ",".join("?" * len(ENGINE_ELEMENTS)),
                    [schema, *ENGINE_ELEMENTS]):
                groups.setdefault(keys, {}).setdefault(element, value)
            for keys, values in groups.items():
                if any(_keys_compatible(keys, mk) for mk in model_keys):
                    option = self._option(values)
                    if option is not None:
                        options.add(option)
        return _clean(options)

    def _option(self, values: dict[int, str]) -> EngineOption | None:
        values = dict(values)
        engine = values.get(EL_ENGINE_MODEL)
        if engine:
            # an engine model brings its own values (enginemodelpattern)
            for element, value in self.db.execute(
                    "SELECT emp.elementid, emp.attributeid FROM enginemodel em "
                    "JOIN enginemodelpattern emp ON emp.enginemodelid = em.id "
                    "WHERE em.name = ? ORDER BY emp.id", (engine,)):
                values.setdefault(element, value)
        size = litres(values.get(EL_DISPLACEMENT_L))
        if size is None and values.get(EL_DISPLACEMENT_CC):
            try:
                size = litres(Decimal(values[EL_DISPLACEMENT_CC]) / 1000)
            except (InvalidOperation, ValueError):
                size = None
        try:
            cylinders = int(values.get(EL_CYLINDERS) or 0) or None
        except ValueError:
            cylinders = None
        if size is None and cylinders is None and not engine:
            return None          # only a fuel type: not an engine choice
        fuel = values.get(EL_FUEL)
        elec = values.get(EL_ELECTRIFICATION)
        return EngineOption(
            displacement_l=size, cylinders=cylinders,
            engine_model=(engine or "").strip() or None,
            fuel=self._name("fueltype", fuel) if fuel else None,
            electrification=self._name("electrificationlevel", elec)
            if elec else None)


def _clean(options: set[EngineOption]) -> list[EngineOption]:
    """Drop an option when another one says the same and more."""
    def covers(big: EngineOption, small: EngineOption) -> bool:
        return big != small and all(
            s is None or s == b for b, s in zip(big.fields(), small.fields()))
    kept = [o for o in options if not any(covers(b, o) for b in options)]
    return sorted(kept, key=lambda o: (
        float(o.displacement_l or 0), o.cylinders or 0, o.engine_model or "",
        o.fuel or "", o.electrification or ""))
