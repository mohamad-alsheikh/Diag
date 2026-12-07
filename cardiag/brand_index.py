"""The brand list on the first screen: loading, search filter and tile layout.

The list lives in cardiag/data/brands/index.json, not in the code. Every brand
is shown. Only a brand marked "ready" (it has a brand file with module data)
opens the full app; any other brand opens in generic OBD2 mode. No window code
here, so it can be tested.

Each brand also lists its WMI codes (the first VIN characters) and an optional
family, so the VIN can be checked against the chosen brand (see vin.py).
"other_makes" are makes with no tile (e.g. Skoda) that share a family with one.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from .diag.brands import BRANDS_DIR, BrandDataError

INDEX_FILE = BRANDS_DIR / "index.json"

# Arabic letters people write in more than one way, mapped to one form
_AR_FOLD = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي",
    "ؤ": "و", "ئ": "ي", "ـ": None,
})
_NOT_LETTER = re.compile(r"[\W_]+")
_WMI = re.compile(r"^[A-HJ-NPR-Z0-9]{3}$")


@dataclass(frozen=True)
class BrandEntry:
    key: str
    names: dict[str, str] = field(hash=False, compare=False)
    ready: bool = False
    brand_file: str | None = None
    aliases: tuple[str, ...] = ()
    wmi: tuple[str, ...] = ()
    family: str | None = None
    shared: bool = False        # one WMI used by several makes of the family

    @property
    def group(self) -> str:
        """Makes with the same group count as the same brand in the VIN check."""
        return self.family or self.key

    def name(self, lang: str) -> str:
        return self.names.get(lang) or self.names["en"]

    def other_name(self, lang: str) -> str:
        """The name in the other language, shown small under the main one."""
        return self.names["ar" if lang == "en" else "en"]

    @property
    def search_keys(self) -> tuple[str, ...]:
        return tuple(normalize(t) for t in (*self.names.values(), *self.aliases))


def normalize(text: str) -> str:
    """Lower case, no accents or Arabic vowel marks, one form for each Arabic
    letter, and no spaces or punctuation: 'Mercedes-Benz' -> 'mercedesbenz',
    'أودي' -> 'اودي'."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.casefold().translate(_AR_FOLD)
    return _NOT_LETTER.sub("", text)


def _wmi_list(obj: dict, key: str, path: str) -> tuple[str, ...]:
    wmi = obj.get("wmi", [])
    if not isinstance(wmi, list) or not all(isinstance(w, str) and _WMI.match(w)
                                            for w in wmi):
        raise BrandDataError(f"{path}: {key}: 'wmi' must be a list of 3-character VIN codes")
    return tuple(wmi)


def parse_index(data: dict, path: str = "index.json") -> tuple[BrandEntry, ...]:
    """The brand tiles, in screen order."""
    return parse_makes(data, path)[:len(data["brands"])]


def parse_makes(data: dict, path: str = "index.json") -> tuple[BrandEntry, ...]:
    """The brand tiles followed by the other makes (no tile), all checked:
    unique keys, both names, valid WMI codes, and no WMI code listed twice."""
    brands = data.get("brands") if isinstance(data, dict) else None
    if not isinstance(brands, list) or not brands:
        raise BrandDataError(f"{path}: 'brands' must be a list")
    others = data.get("other_makes", [])
    if not isinstance(others, list):
        raise BrandDataError(f"{path}: 'other_makes' must be a list")
    entries, keys, seen_wmi = [], set(), set()
    for n, obj in enumerate(brands + others):
        tile = n < len(brands)
        key = obj.get("key")
        if not key or key in keys:
            raise BrandDataError(f"{path}: missing or repeated key {key!r}")
        keys.add(key)
        if not obj.get("en") or not obj.get("ar"):
            raise BrandDataError(f"{path}: {key} needs both 'en' and 'ar'")
        ready = obj.get("ready", False if not tile else None)
        if not isinstance(ready, bool):
            raise BrandDataError(f"{path}: {key}: 'ready' must be true or false")
        brand_file = obj.get("brand_file")
        if ready and not brand_file:
            raise BrandDataError(f"{path}: {key} is ready but has no 'brand_file'")
        if not tile and ready:
            raise BrandDataError(f"{path}: {key}: other makes cannot be ready")
        wmi = _wmi_list(obj, key, path)
        repeated = seen_wmi.intersection(wmi)
        if repeated or len(set(wmi)) != len(wmi):
            raise BrandDataError(f"{path}: {key}: WMI listed twice: {sorted(repeated)}")
        seen_wmi.update(wmi)
        entries.append(BrandEntry(key=key, names={"en": obj["en"], "ar": obj["ar"]},
                                  ready=ready, brand_file=brand_file,
                                  aliases=tuple(obj.get("aliases", ())),
                                  wmi=wmi, family=obj.get("family"),
                                  shared=bool(obj.get("shared"))))
    return tuple(entries)


@lru_cache(maxsize=None)
def _load_makes() -> tuple[tuple[BrandEntry, ...], int]:
    try:
        with open(INDEX_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise BrandDataError(f"{INDEX_FILE.name}: {e}") from e
    makes = parse_makes(data, INDEX_FILE.name)
    return makes, len(data["brands"])


def load_brand_index() -> tuple[BrandEntry, ...]:
    """The brand tiles of the first screen."""
    makes, tiles = _load_makes()
    return makes[:tiles]


def load_all_makes() -> tuple[BrandEntry, ...]:
    """Every make with WMI codes: the tiles and the other makes."""
    return _load_makes()[0]


def filter_brands(entries, query: str) -> list[BrandEntry]:
    """Brands whose Arabic or English name (or another common spelling)
    contains what was typed. An empty search shows every brand."""
    q = normalize(query)
    if not q:
        return list(entries)
    return [e for e in entries if any(q in k for k in e.search_keys)]


def find_brand(entries, key: str | None) -> BrandEntry | None:
    return next((e for e in entries if e.key == key), None)


def grid_columns(width: int, tile_width: int, lo: int = 2, hi: int = 8) -> int:
    """How many tiles fit side by side in a window this wide."""
    return max(lo, min(hi, width // max(1, tile_width)))


def grid_positions(count: int, columns: int, rtl: bool = False) -> list[tuple[int, int]]:
    """(row, column) for each tile, filled row by row: from the left in
    English and from the right in Arabic."""
    columns = max(1, columns)
    out = []
    for i in range(count):
        row, col = divmod(i, columns)
        out.append((row, columns - 1 - col if rtl else col))
    return out
