"""Model and engine lists for the "Model and engine" window on step 2.

Two lists are merged:
- our Gulf list (cardiag/data/vehicles/gulf.json): models and engines sold in
  the GCC, for every common brand. It is a draft; every line has `source` and
  `verified` (false until the technician confirms it on a real car);
- NHTSA's lists from the vPIC file on this computer (vpic/catalog.py), which
  know US and Canadian cars only.

Each engine line says which list it came from. No window code here, so it can
be tested.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .vehicle_ident import FUELS, VehicleIdent
from .vpic.catalog import EngineOption, VpicCatalog

log = logging.getLogger("cardiag.vehicle_lists")

GULF_FILE = Path(__file__).parent / "data" / "vehicles" / "gulf.json"
ORIGIN_GULF = "gulf"
ORIGIN_NHTSA = "nhtsa"


def _norm(text: str | None) -> str:
    """'Mercedes-Benz' and 'MERCEDES BENZ' match; so do 'X-Trail' and 'XTRAIL'."""
    return re.sub(r"[^0-9a-z]", "", (text or "").lower())


def _in_years(item: dict, year: int | None) -> bool:
    if year is None:
        return True
    start, end = item.get("from"), item.get("to")
    return (start is None or start <= year) and (end is None or year <= end)


@dataclass(frozen=True)
class EngineChoice:
    option: EngineOption
    origin: str                  # ORIGIN_GULF or ORIGIN_NHTSA
    verified: bool = False


class GulfList:
    def __init__(self, path=None):
        with open(path or GULF_FILE, encoding="utf-8") as f:
            data = json.load(f)
        self.makes: dict[str, list[dict]] = {
            _norm(make): models for make, models in data["makes"].items()}

    def models_for(self, make: str | None, year: int | None = None) -> list[str]:
        return [m["name"] for m in self.makes.get(_norm(make), [])
                if _in_years(m, year)]

    def engines_for(self, make: str | None, model: str | None,
                    year: int | None = None) -> list[EngineChoice]:
        out = []
        for m in self.makes.get(_norm(make), []):
            if _norm(m["name"]) != _norm(model) or not _in_years(m, year):
                continue
            for e in m["engines"]:
                if not _in_years(e, year):
                    continue
                fuel, electrification = FUELS.get(e.get("fuel") or "", (None, None))
                option = EngineOption(displacement_l=e.get("l"), cylinders=e.get("cyl"),
                                      engine_model=e.get("code"), fuel=fuel,
                                      electrification=electrification)
                choice = EngineChoice(option, ORIGIN_GULF, bool(e.get("verified")))
                if choice not in out:
                    out.append(choice)
        return out


@lru_cache(maxsize=1)
def gulf_list() -> GulfList:
    return GulfList()


def _fuel_kind(o: EngineOption) -> str:
    return VehicleIdent("", "", fuel=o.fuel, electrification=o.electrification).fuel_key


def _same_engine(gulf: EngineOption, nhtsa: EngineOption) -> bool:
    """Same size, cylinders and kind of fuel. NHTSA's "engine model" is often
    a family name (e.g. "GDI THETA-II"), so a different code does not make a
    different engine; the Gulf line is the one shown."""
    if gulf.displacement_l != nhtsa.displacement_l:
        return False
    if gulf.cylinders and nhtsa.cylinders and gulf.cylinders != nhtsa.cylinders:
        return False
    kinds = {_fuel_kind(gulf), _fuel_kind(nhtsa)} - {""}
    return len(kinds) <= 1 or kinds == {"gasoline"}


class ModelLists:
    """The merged lists. catalog is the NHTSA file (None when not installed)."""

    def __init__(self, catalog: VpicCatalog | None, gulf: GulfList | None = None):
        self.catalog = catalog
        self.gulf = gulf if gulf is not None else gulf_list()

    @property
    def has_nhtsa(self) -> bool:
        return self.catalog is not None

    def models_for(self, make: str | None, year: int | None = None) -> list[str]:
        """Gulf and NHTSA models of the make, sorted; one name per model."""
        names = {_norm(n): n for n in self._nhtsa("models_for", make, year) or []}
        names.update({_norm(n): n for n in self.gulf.models_for(make, year)})
        return sorted(names.values(), key=str.casefold)

    def engines_for(self, make: str | None, model: str | None,
                    year: int | None = None) -> list[EngineChoice]:
        """The Gulf list's engines first, then NHTSA's that are not the same."""
        out = self.gulf.engines_for(make, model, year)
        for option in self._nhtsa("engines_for", make, model, year) or []:
            if not any(_same_engine(c.option, option) for c in out):
                out.append(EngineChoice(option, ORIGIN_NHTSA))
        return out

    def _nhtsa(self, name, make, *args):
        if self.catalog is None or not make:
            return None
        if name == "engines_for" and not args[0]:
            return None
        try:
            return getattr(self.catalog, name)(make, *args)
        except sqlite3.Error:
            log.exception("NHTSA list failed")
            return None
