"""Data contract shared by the core, the MCP server and the CLI."""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

MAX_ISSUE_TEXT = 300
_INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf"})


def safe_text(value: object, *, max_length: int = MAX_ISSUE_TEXT) -> str:
    """Make untrusted text safe to display: one bounded line without invisible characters."""
    cleaned = "".join(
        " " if char.isspace() else char
        for char in str(value)
        if char.isspace() or unicodedata.category(char) not in _INVISIBLE_CATEGORIES
    )
    collapsed = " ".join(cleaned.split())
    return collapsed if len(collapsed) <= max_length else collapsed[: max_length - 1] + "…"


def _reject_invisible(value: str) -> str:
    for char in value:
        if unicodedata.category(char) in _INVISIBLE_CATEGORIES:
            raise ValueError(f"görünmeyen veya kontrol karakteri içeriyor (U+{ord(char):04X})")
    return value


def _blank_to_none(value: Any) -> Any:
    return None if isinstance(value, str) and not value.strip() else value


SafeText = Annotated[str, BeforeValidator(safe_text)]
OptionalSafeText = Annotated[
    str | None, BeforeValidator(lambda value: None if value is None else safe_text(value))
]
CleanStr = Annotated[str, AfterValidator(_reject_invisible)]
OptionalCode = Annotated[
    Annotated[CleanStr, Field(max_length=64)] | None, BeforeValidator(_blank_to_none)
]
Quantity = Annotated[Decimal, Field(max_digits=18, decimal_places=4)]


class SourceFormat(StrEnum):
    CSV = "csv"
    XML = "xml"
    SQLITE = "sqlite"


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class IssueCode(StrEnum):
    """Stable machine-readable identifiers. Declaration order is the display order."""

    XML_SCHEMA = "xml_schema"
    INVALID_VALUE = "invalid_value"
    MISSING_BARCODE = "missing_barcode"
    BARCODE_SCIENTIFIC = "barcode_scientific"
    BARCODE_CHECK_DIGIT = "barcode_check_digit"
    BARCODE_FORMAT = "barcode_format"
    DUPLICATE_RECORD = "duplicate_record"
    DUPLICATE_BARCODE = "duplicate_barcode"
    DUPLICATE_SERIAL = "duplicate_serial"
    SERIAL_QUANTITY = "serial_quantity"
    NEGATIVE_STOCK = "negative_stock"
    OUT_OF_STOCK = "out_of_stock"
    BELOW_CRITICAL = "below_critical"


class DuplicateKind(StrEnum):
    RECORD = "record"
    BARCODE = "barcode"
    SERIAL = "serial"


class StockStatus(StrEnum):
    OUT_OF_STOCK = "out_of_stock"
    BELOW_CRITICAL = "below_critical"


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RuleInfo(FrozenModel):
    """One entry of the rule catalogue."""

    code: IssueCode
    severity: Severity
    title: str
    description: str


_RULES: tuple[tuple[IssueCode, Severity, str, str], ...] = (
    (
        IssueCode.XML_SCHEMA,
        Severity.ERROR,
        "XML şema hatası",
        "Eleman XSD şemasına uymuyor: eksik, fazla, yanlış sırada veya yanlış türde.",
    ),
    (
        IssueCode.INVALID_VALUE,
        Severity.ERROR,
        "Geçersiz değer",
        "Satır okunamadı: zorunlu alan boş, sayı biçimi hatalı veya sütun sayısı tutmuyor.",
    ),
    (IssueCode.MISSING_BARCODE, Severity.ERROR, "Eksik barkod", "Kayıtta barkod yok."),
    (
        IssueCode.BARCODE_SCIENTIFIC,
        Severity.ERROR,
        "Bozulmuş barkod",
        "Barkod Excel tarafından bilimsel gösterime çevrilmiş, haneler kaybolmuş.",
    ),
    (
        IssueCode.BARCODE_CHECK_DIGIT,
        Severity.ERROR,
        "Hatalı kontrol hanesi",
        "GTIN uzunluğunda ama son hane diğer hanelerle uyuşmuyor.",
    ),
    (
        IssueCode.BARCODE_FORMAT,
        Severity.WARNING,
        "GTIN dışı barkod",
        "Barkod 8, 12, 13 veya 14 haneli bir GTIN değil. Dahili kod olabilir.",
    ),
    (
        IssueCode.DUPLICATE_RECORD,
        Severity.ERROR,
        "Mükerrer kayıt",
        "Aynı SKU, depo, lot ve seri birden fazla satırda.",
    ),
    (
        IssueCode.DUPLICATE_BARCODE,
        Severity.ERROR,
        "Paylaşılan barkod",
        "Aynı barkod farklı SKU'lara atanmış.",
    ),
    (
        IssueCode.DUPLICATE_SERIAL,
        Severity.ERROR,
        "Mükerrer seri numarası",
        "Aynı SKU ve seri numarası birden fazla depo veya lotta görünüyor.",
    ),
    (
        IssueCode.SERIAL_QUANTITY,
        Severity.WARNING,
        "Seri miktarı uyumsuz",
        "Seri takipli bir satırda miktar 0 veya 1 olmalı.",
    ),
    (IssueCode.NEGATIVE_STOCK, Severity.ERROR, "Negatif stok", "Miktar sıfırın altında."),
    (
        IssueCode.OUT_OF_STOCK,
        Severity.WARNING,
        "Stok tükenmiş",
        "Kritik seviyesi tanımlı üründe depodaki toplam miktar sıfır veya altında.",
    ),
    (
        IssueCode.BELOW_CRITICAL,
        Severity.WARNING,
        "Kritik seviyenin altında",
        "Depodaki toplam miktar kritik seviyenin altında.",
    ),
)

RULES: Mapping[IssueCode, RuleInfo] = MappingProxyType(
    {
        code: RuleInfo(code=code, severity=severity, title=title, description=description)
        for code, severity, title, description in _RULES
    }
)


class SourceFile(FrozenModel):
    """A file inside the data root that can be audited."""

    name: str = Field(description="Path relative to the data root, always with forward slashes")
    format: SourceFormat
    size_bytes: int


class InventoryRecord(BaseModel):
    """One stock line. Construction fails for anything that cannot be trusted as data."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    row: int = Field(ge=1, description="1-based record number, header excluded")
    line: int | None = Field(default=None, description="Physical line in the source file")
    sku: Annotated[CleanStr, Field(min_length=1, max_length=64)]
    barcode: OptionalCode = None
    name: Annotated[CleanStr, Field(min_length=1, max_length=200)]
    unit: Annotated[CleanStr, Field(min_length=1, max_length=16)]
    warehouse: Annotated[CleanStr, Field(min_length=1, max_length=64)]
    quantity: Quantity
    critical_level: Annotated[Quantity, Field(ge=0)]
    lot_no: OptionalCode = None
    serial_no: OptionalCode = None


class Issue(FrozenModel):
    """One finding. Text fields are sanitised because they may quote untrusted file content."""

    code: IssueCode
    severity: Severity
    message: SafeText
    row: int | None = None
    line: int | None = None
    sku: OptionalSafeText = None
    field: OptionalSafeText = None
    value: OptionalSafeText = None
    related_rows: tuple[int, ...] = ()

    @classmethod
    def create(cls, code: IssueCode, message: str, **fields: Any) -> Issue:
        """Build an issue with the severity defined by the rule catalogue."""
        return cls(code=code, severity=RULES[code].severity, message=message, **fields)


class LoadedDataset(FrozenModel):
    """Parsed file: usable records plus the problems found while reading."""

    source: str = Field(description="File name without its directory")
    format: SourceFormat
    total_rows: int
    records: tuple[InventoryRecord, ...]
    issues: tuple[Issue, ...] = ()


class BarcodeCheck(FrozenModel):
    barcode: OptionalSafeText
    valid: bool = Field(description="True only for a GTIN with a correct check digit")
    gtin_type: str | None = Field(default=None, description="GTIN-8, GTIN-12, GTIN-13 or GTIN-14")
    expected_check_digit: int | None = None
    issue_code: IssueCode | None = None
    message: SafeText


class DuplicateGroup(FrozenModel):
    kind: DuplicateKind
    key: SafeText = Field(description="Human-readable value shared by the rows")
    rows: tuple[int, ...]
    skus: tuple[str, ...]


class StockAlert(FrozenModel):
    sku: str
    name: str
    warehouse: str
    unit: str
    quantity: Decimal = Field(description="Total in the warehouse, repeated records counted once")
    critical_level: Decimal
    shortage: Decimal = Field(description="critical_level - quantity")
    status: StockStatus
    rows: tuple[int, ...]


class ItemLookup(FrozenModel):
    query: SafeText
    records: tuple[InventoryRecord, ...]
    issues: tuple[Issue, ...]


class AuditSummary(FrozenModel):
    total_rows: int
    parsed_rows: int
    rejected_rows: int
    errors: int
    warnings: int
    by_code: dict[IssueCode, int]
    passed: bool = Field(description="True when there is no error; warnings do not fail a file")


class AuditReport(FrozenModel):
    source: str
    format: SourceFormat
    summary: AuditSummary
    issues: tuple[Issue, ...]
