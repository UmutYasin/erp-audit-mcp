"""Read CSV, XML and SQLite files into records without ever modifying them."""

from __future__ import annotations

import csv
import io
import re
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import NoReturn
from urllib.parse import quote
from xml.parsers import expat

from lxml import etree
from pydantic import ValidationError
from pydantic_core import ErrorDetails

from erp_audit.core.errors import DataFormatError
from erp_audit.core.models import (
    InventoryRecord,
    Issue,
    IssueCode,
    LoadedDataset,
    SourceFormat,
    safe_text,
)
from erp_audit.core.sandbox import detect_format
from erp_audit.core.validators import (
    ITEM_TAG,
    ROOT_TAG,
    XML_FIELDS,
    start_line,
    validate_xml_schema,
)

DEFAULT_MAX_ROWS = 200_000

_FIELD_LABELS = {
    "sku": "SKU",
    "barcode": "Barkod",
    "name": "Ürün adı",
    "unit": "Birim",
    "warehouse": "Depo",
    "quantity": "Miktar",
    "critical_level": "Kritik seviye",
    "lot_no": "Lot numarası",
    "serial_no": "Seri numarası",
}
_OPTIONAL_FIELDS = frozenset({"barcode", "lot_no", "serial_no"})
_NUMERIC_FIELDS = ("quantity", "critical_level")
# Same notation as xs:decimal, so all three formats accept the same numbers.
_PLAIN_DECIMAL = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)", re.ASCII)
# Stands for a BLOB cell. Pydantic would silently decode bytes to text.
_BLOB = object()
# A crafted generated column could otherwise build a value of up to 1 GB.
_MAX_SQLITE_VALUE_BYTES = 1_000_000
_JOURNAL_MAGIC = bytes.fromhex("d9d505f920a163d7")


@dataclass(slots=True)
class _RowCollector:
    """Gathers the outcome of every row and enforces the row limit."""

    max_rows: int
    total_rows: int = 0
    records: list[InventoryRecord] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    def next_row(self) -> int:
        self.total_rows += 1
        if self.total_rows > self.max_rows:
            raise _too_many_rows(self.max_rows)
        return self.total_rows

    def add(self, line: int | None, values: Mapping[str, object]) -> None:
        row = self.next_row()
        numbers = {name: _to_decimal(values[name]) for name in _NUMERIC_FIELDS}
        try:
            record = InventoryRecord.model_validate({**values, **numbers, "row": row, "line": line})
        except ValidationError as error:
            self.issues.extend(
                _invalid_field(row, line, values, detail)
                for detail in error.errors(include_url=False)
            )
        else:
            self.records.append(record)


def load_dataset(path: Path, *, max_rows: int = DEFAULT_MAX_ROWS) -> LoadedDataset:
    """Read a file; rows that cannot be trusted become issues instead of records."""
    source_format = detect_format(path)
    collector = _RowCollector(max_rows)
    _READERS[source_format](path, collector)
    if not collector.total_rows and not collector.issues:
        raise DataFormatError("Dosyada kayıt yok, denetlenecek veri bulunamadı.")
    return LoadedDataset(
        source=path.name,
        format=source_format,
        total_rows=collector.total_rows,
        records=tuple(collector.records),
        issues=tuple(collector.issues),
    )


def _read_bytes(path: Path) -> bytes:
    try:
        data = path.read_bytes()
    except OSError:
        raise DataFormatError(
            "Dosya okunamadı. Başka bir program kilitlemiş olabilir veya okuma izniniz yok."
        ) from None
    if not data.strip():
        raise DataFormatError("Dosya boş.")
    return data


def _too_many_rows(max_rows: int) -> DataFormatError:
    limit = f"{max_rows:,}".replace(",", ".")
    return DataFormatError(f"Dosyada {limit} kayıttan fazlası var. Dosyayı parçalara bölün.")


# --- Rows -------------------------------------------------------------------------------


def _to_decimal(value: object) -> Decimal | None:
    """Convert plain decimal text; anything ambiguous becomes None and is reported."""
    if not isinstance(value, str) or not _PLAIN_DECIMAL.fullmatch(value.strip()):
        return None
    return Decimal(value.strip())


def _invalid_field(
    row: int, line: int | None, values: Mapping[str, object], detail: ErrorDetails
) -> Issue:
    name = str(detail["loc"][0])
    raw = values.get(name)
    sku = values["sku"]
    return Issue.create(
        IssueCode.INVALID_VALUE,
        f"{_FIELD_LABELS[name]} {_describe_problem(raw, detail)}",
        row=row,
        line=line,
        sku=sku.strip() or None if isinstance(sku, str) else None,
        field=name,
        value="BLOB" if raw is _BLOB else raw,
    )


def _describe_problem(raw: object, detail: ErrorDetails) -> str:
    context = detail.get("ctx", {})
    if raw is _BLOB:
        return "ikili veri (BLOB) olarak saklanmış, metin veya sayı olmalı."
    if raw is None or not str(raw).strip():
        return "boş. Bu alan zorunlu, kaynak sistemde doldurun."
    match detail["type"]:
        case "decimal_type":
            return (
                f"sayı olarak okunamadı: '{safe_text(raw, max_length=40)}'. Ondalık ayırıcı "
                "nokta olmalı, binlik ayırıcı kullanılmamalı (örnek: 1250.5)."
            )
        case "greater_than_equal":
            return f"negatif olamaz: {safe_text(raw, max_length=40)}."
        case "too_long":
            return (
                f"çok uzun: {context['actual_length']} karakter, en fazla "
                f"{context['max_length']} olabilir."
            )
        case "value_error":
            return f"{context['error']}. Karakteri silip yeniden yazın."
        case _:
            return (
                "sınırların dışında: ondalık kısım en fazla 4, tam kısım en fazla 14 hane olabilir."
            )


def _require_columns(names: Iterable[str]) -> None:
    missing = _FIELD_LABELS.keys() - _OPTIONAL_FIELDS - set(names)
    if missing:
        listed = ", ".join(name for name in _FIELD_LABELS if name in missing)
        raise DataFormatError(
            f"Zorunlu sütun eksik: {listed}. Beklenen sütunlar: {', '.join(_FIELD_LABELS)}."
        )


# --- CSV --------------------------------------------------------------------------------


def _read_csv(path: Path, collector: _RowCollector) -> None:
    text = _decode_csv(_read_bytes(path))
    delimiter = _detect_delimiter(text)
    rows = _csv_rows(text, delimiter)
    _, header = next(rows, (0, []))
    columns = _map_columns(header)
    for line, cells in rows:
        if len(cells) == len(header):
            collector.add(line, {name: cells[index] for name, index in columns.items()})
            continue
        collector.issues.append(
            Issue.create(
                IssueCode.INVALID_VALUE,
                f"Kayıtta {len(cells)} sütun var, başlıkta {len(header)}. Ayraç eksik olabilir "
                f"veya içinde '{delimiter}' geçen bir değer çift tırnağa alınmamıştır.",
                row=collector.next_row(),
                line=line,
                # Cells after the first one may have shifted, so only a leading SKU is reliable.
                sku=(cells[0].strip() or None) if columns["sku"] == 0 else None,
                value=delimiter.join(cells),
            )
        )


def _decode_csv(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1254"):
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\0" not in text:
            return text
    raise DataFormatError("Dosya kodlaması okunamadı. CSV'yi UTF-8 olarak yeniden kaydedin.")


def _detect_delimiter(text: str) -> str:
    header = next((line for line in io.StringIO(text, newline="") if line.strip()), "")
    return max(",;", key=header.count)


def _csv_rows(text: str, delimiter: str) -> Iterator[tuple[int, list[str]]]:
    """Yield (first physical line, cells) for every row that has any content."""
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    line = 1
    try:
        for cells in reader:
            if any(cell.strip() for cell in cells):
                yield line, cells
            line = reader.line_num + 1
    except csv.Error:
        raise DataFormatError(
            f"CSV dosyası {line}. satırda başlayan kayıtta okunamadı. Çift tırnaklar kapanmamış "
            "veya bir hücre çok uzun olabilir."
        ) from None


def _map_columns(header: Sequence[str]) -> dict[str, int]:
    names = [name.strip().lower() for name in header]
    repeated = [name for name in _FIELD_LABELS if names.count(name) > 1]
    if repeated:
        raise DataFormatError(f"Başlıkta aynı sütun birden fazla kez var: {', '.join(repeated)}.")
    _require_columns(names)
    return {name: names.index(name) for name in _FIELD_LABELS if name in names}


# --- XML --------------------------------------------------------------------------------


class _PrologEnd(Exception):
    """Raised at the root element, after which a DOCTYPE is no longer possible."""


def _read_xml(path: Path, collector: _RowCollector) -> None:
    root = _parse_xml(_read_bytes(path))
    if len(root) > collector.max_rows:
        raise _too_many_rows(collector.max_rows)
    collector.issues.extend(validate_xml_schema(root))
    rejected = {issue.row for issue in collector.issues}
    for row, item in enumerate(root.iterchildren(ITEM_TAG), start=1):
        if row in rejected:
            collector.next_row()
        else:
            collector.add(start_line(item), {XML_FIELDS[child.tag]: child.text for child in item})


def _parse_xml(data: bytes) -> etree._Element:
    _reject_doctype(data)
    parser = etree.XMLParser(
        resolve_entities=False,
        load_dtd=False,
        no_network=True,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as error:
        raise _malformed_xml(error.lineno) from None
    # Second line of defence, should the two parsers ever read a prolog differently.
    if root.getroottree().docinfo.internalDTD is not None:
        raise _doctype_error()
    if root.tag != ROOT_TAG:
        raise DataFormatError(
            f"Kök eleman '{safe_text(root.tag, max_length=80)}', beklenen ad alanı (xmlns) "
            f"olmadan '{ROOT_TAG}'."
        )
    return root


def _reject_doctype(data: bytes) -> None:
    """Refuse a DOCTYPE before any entity in it is declared.

    libxml2 expands entities in attribute values while parsing, even when told not to resolve
    them, so looking at the finished tree would be too late. Expat stops at the declaration.
    """

    def on_doctype(*_: object) -> NoReturn:
        raise _doctype_error()

    def on_root(*_: object) -> NoReturn:
        raise _PrologEnd

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = on_doctype
    parser.StartElementHandler = on_root
    try:
        parser.Parse(data, True)
    except _PrologEnd:
        return
    except expat.ExpatError as error:
        raise _malformed_xml(error.lineno) from None
    except (LookupError, ValueError):
        raise DataFormatError(
            "XML dosyasının kodlaması desteklenmiyor. Dosyayı UTF-8 olarak yeniden kaydedin."
        ) from None


def _doctype_error() -> DataFormatError:
    return DataFormatError(
        "XML dosyasında DOCTYPE var, güvenlik nedeniyle okunmadı. DOCTYPE bölümünü silin."
    )


def _malformed_xml(line: int | None) -> DataFormatError:
    return DataFormatError(
        f"XML dosyası bozuk, {line or 1}. satırda okunamadı. Kapanmamış bir etiket veya "
        "&amp; yerine yazılmış & karakteri olabilir."
    )


# --- SQLite -----------------------------------------------------------------------------


def _read_sqlite(path: Path, collector: _RowCollector) -> None:
    _reject_pending_changes(path)
    try:
        # sqlite3's own context manager only ends the transaction and leaves the file open.
        with closing(sqlite3.connect(_sqlite_uri(path), uri=True)) as connection:
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_SQLITE_VALUE_BYTES)
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            # SQLite reads a cut-off last page as zeros instead of reporting it.
            (page_size,) = connection.execute("PRAGMA page_size").fetchone()
            if path.stat().st_size % page_size:
                raise sqlite3.DatabaseError
            names = _sqlite_columns(connection)
            query = f"SELECT {', '.join(names)} FROM inventory ORDER BY rowid"  # noqa: S608
            for cells in connection.execute(query):
                collector.add(None, dict(zip(names, map(_sqlite_value, cells), strict=True)))
    except sqlite3.Error:
        raise DataFormatError(
            "SQLite dosyası okunamadı. Dosya bozuk, şifreli veya beklenen biçimde değil."
        ) from None


def _reject_pending_changes(path: Path) -> None:
    """Refuse a database whose side files still matter.

    `immutable=1` ignores them, which would silently show old data (write-ahead log) or
    uncommitted data (rollback journal).
    """
    # A finished journal may stay on disk, but SQLite wipes its magic number.
    if _read_side_file(path, "-wal") or _read_side_file(path, "-journal") == _JOURNAL_MAGIC:
        raise DataFormatError(
            "Veritabanında tamamlanmamış bir yazma işlemi var (-wal veya -journal dosyası), "
            "yanlış veri okunabilirdi. Veritabanını kullanan programı kapatıp yeniden deneyin."
        )


def _read_side_file(path: Path, suffix: str) -> bytes:
    try:
        with path.with_name(f"{path.name}{suffix}").open("rb") as stream:
            return stream.read(len(_JOURNAL_MAGIC))
    except FileNotFoundError:
        return b""
    except OSError:
        raise DataFormatError(
            f"Veritabanının yanındaki {suffix} dosyası okunamadı, verinin güncel olduğu "
            "doğrulanamıyor. Veritabanını kullanan programı kapatıp yeniden deneyin."
        ) from None


def _sqlite_uri(path: Path) -> str:
    absolute = path.absolute().as_posix()
    prefix = "" if absolute.startswith("/") else "/"
    return f"file://{prefix}{quote(absolute, safe='/:')}?mode=ro&immutable=1"


def _sqlite_columns(connection: sqlite3.Connection) -> list[str]:
    """Return the known columns of the inventory table. Names come from our list, not the file."""
    table = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND lower(name) = 'inventory'"
    ).fetchone()
    if table is None:
        raise DataFormatError("Veritabanında 'inventory' adlı bir tablo yok.")
    present = {str(row[1]).lower() for row in connection.execute("PRAGMA table_xinfo(inventory)")}
    _require_columns(present)
    return [name for name in _FIELD_LABELS if name in present]


def _sqlite_value(value: object) -> object:
    """Bring a cell to the text form the other formats have."""
    if isinstance(value, bytes):
        return _BLOB
    if isinstance(value, float):
        # 15 significant digits are what a REAL holds exactly; more would show binary noise.
        return str(int(value)) if value.is_integer() else format(value, ".15g")
    return str(value) if isinstance(value, int) else value


_READERS: Mapping[SourceFormat, Callable[[Path, _RowCollector], None]] = {
    SourceFormat.CSV: _read_csv,
    SourceFormat.XML: _read_xml,
    SourceFormat.SQLITE: _read_sqlite,
}
