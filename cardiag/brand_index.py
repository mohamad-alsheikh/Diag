"""The brand list on the first screen: loading, search filter and tile layout.

The list lives in cardiag/data/brands/index.json, not in the code. Every brand
is shown. Only a brand marked "ready" (it has a brand file with module data)
opens the full app; any other brand opens in generic OBD2 mode. No window code
here, so it can be tested.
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


@dataclass(frozen=True)
class BrandEntry:
    key: str
    names: dict[str, str] = field(hash=False, compare=False)
    ready: bool = False
    brand_file: str | None = None
    aliases: tuple[str, ...] = ()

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


def parse_index(data: dict, path: str = "index.json") -> tuple[BrandEntry, ...]:
    brands = data.get("brands") if isinstance(data, dict) else None
    if not isinstance(brands, list) or not brands:
        raise BrandDataError(f"{path}: 'brands' must be a list")
    entries, keys = [], set()
    for obj in brands:
        key = obj.get("key")
        if not key or key in keys:
            raise BrandDataError(f"{path}: missing or repeated key {key!r}")
        keys.add(key)
        if not obj.get("en") or not obj.get("ar"):
            raise BrandDataError(f"{path}: {key} needs both 'en' and 'ar'")
        ready = obj.get("ready")
        if not isinstance(ready, bool):
            raise BrandDataError(f"{path}: {key}: 'ready' must be true or false")
        brand_file = obj.get("brand_file")
        if ready and not brand_file:
            raise BrandDataError(f"{path}: {key} is ready but has no 'brand_file'")
        entries.append(BrandEntry(key=key, names={"en": obj["en"], "ar": obj["ar"]},
                                  ready=ready, brand_file=brand_file,
                                  aliases=tuple(obj.get("aliases", ()))))
    return tuple(entries)


@lru_cache(maxsize=None)
def load_brand_index() -> tuple[BrandEntry, ...]:
    try:
        with open(INDEX_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise BrandDataError(f"{INDEX_FILE.name}: {e}") from e
    return parse_index(data, INDEX_FILE.name)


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
