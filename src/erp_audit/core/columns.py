"""Match the column headers of CSV and SQLite files to the fields of a record."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from erp_audit.core.errors import DataFormatError
from erp_audit.core.models import safe_text

OPTIONAL_FIELDS = frozenset({"barcode", "lot_no", "serial_no"})
# Accepted Turkish headers per field. The first one is suggested in error messages.
ALIASES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "sku": ("Stok Kodu", "Ürün Kodu", "Malzeme Kodu"),
        "barcode": ("Barkod", "Barkod No", "Barkod Numarası"),
        "name": ("Ürün Adı", "Stok Adı", "Malzeme Adı"),
        "unit": ("Birim", "Ölçü Birimi"),
        "warehouse": ("Depo", "Depo Adı", "Depo Kodu"),
        "quantity": ("Miktar", "Stok Miktarı", "Adet"),
        "critical_level": (
            "Kritik Seviye",
            "Kritik Stok",
            "Kritik Stok Seviyesi",
            "Minimum Stok",
            "Asgari Stok",
        ),
        "lot_no": ("Lot No", "Lot Numarası", "Parti No"),
        "serial_no": ("Seri No", "Seri Numarası"),
    }
)

_SEPARATORS = re.compile(r"[\W_]+")


def match_columns(names: Sequence[str]) -> dict[str, int]:
    """Return the position of every known field; unknown columns are ignored.

    The field's own name wins over its aliases. Two candidates for one field are an error,
    because choosing one would be a guess.
    """
    folded = [_fold(name) for name in names]
    columns: dict[str, int] = {}
    for field, aliases in ALIASES.items():
        positions = _positions(folded, (field,)) or _positions(folded, aliases)
        if len(positions) > 1:
            raise _ambiguous_columns([names[position] for position in positions])
        if positions:
            columns[field] = positions[0]
    missing = [field for field in ALIASES if field not in columns and field not in OPTIONAL_FIELDS]
    if missing:
        raise DataFormatError(
            f"Zorunlu sütun eksik: {_suggest(missing)}. Beklenen sütunlar: {_suggest(ALIASES)}."
        )
    return columns


def _fold(name: str) -> str:
    """Ignore case, Turkish accents and punctuation: 'STOK_ADI' and 'Stok Adı' are equal."""
    decomposed = unicodedata.normalize("NFKD", name.replace("ı", "i"))
    letters = "".join(char for char in decomposed if not unicodedata.combining(char))
    return _SEPARATORS.sub(" ", letters.casefold()).strip()


def _positions(folded: Sequence[str], candidates: Sequence[str]) -> list[int]:
    wanted = {_fold(candidate) for candidate in candidates}
    return [position for position, name in enumerate(folded) if name in wanted]


def _suggest(fields: Sequence[str] | Mapping[str, object]) -> str:
    return ", ".join(f"{field} ('{ALIASES[field][0]}')" for field in fields)


def _ambiguous_columns(names: Sequence[str]) -> DataFormatError:
    listed = ", ".join(f"'{safe_text(name, max_length=40)}'" for name in names)
    return DataFormatError(
        f"Aynı bilgiye karşılık gelen birden fazla sütun var: {listed}. "
        "Yalnız birini bırakın veya kullanılmayacak olanın adını değiştirin."
    )
