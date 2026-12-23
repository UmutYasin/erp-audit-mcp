"""Barcode, row-level and XML schema rules."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator, Mapping, Sequence
from functools import lru_cache
from types import MappingProxyType

from lxml import etree

from erp_audit.core.models import (
    BarcodeCheck,
    InventoryRecord,
    Issue,
    IssueCode,
    safe_text,
)
from erp_audit.core.reporting import format_quantity
from erp_audit.core.sandbox import sample_data_dir

ROOT_TAG = "InventoryMigration"
ITEM_TAG = "Item"
XML_FIELDS: Mapping[str, str] = MappingProxyType(
    {
        "Sku": "sku",
        "Barcode": "barcode",
        "Name": "name",
        "Unit": "unit",
        "Warehouse": "warehouse",
        "Quantity": "quantity",
        "CriticalLevel": "critical_level",
        "LotNo": "lot_no",
        "SerialNo": "serial_no",
    }
)

_OPTIONAL_TAGS = frozenset({"Barcode", "LotNo", "SerialNo"})
_GTIN_LENGTHS = frozenset({8, 12, 13, 14})
_DIGITS = re.compile(r"\d+", re.ASCII)
# A bare "1E5" may be a legitimate internal code, so a decimal part or a plus sign is required.
_SCIENTIFIC = re.compile(r"\d[.,]\d+E\+?\d+|\d+E\+\d+", re.IGNORECASE | re.ASCII)
# libxml2 stores line numbers in 16 bits; this value means "this line or a later one".
_LAST_EXACT_LINE = 65_535
_ELEMENT_IN_ERROR = re.compile(r"Element '(.+?)'[,:]")
_ATTRIBUTE_IN_ERROR = re.compile(r"attribute '(.+?)'")
# lxml keeps the error log on the shared schema object, so validation is one thread at a time.
_SCHEMA_LOCK = threading.Lock()


def gtin_check_digit(body: str) -> int:
    """Compute the GS1 check digit for the digits that precede it."""
    weighted = (
        int(digit) * (3 if position % 2 == 0 else 1) for position, digit in enumerate(body[::-1])
    )
    return -sum(weighted) % 10


def barcode_problem(barcode: str | None) -> IssueCode | None:
    """Classify a barcode without building a message; None means a valid GTIN."""
    if not barcode:
        return IssueCode.MISSING_BARCODE
    if _SCIENTIFIC.fullmatch(barcode):
        return IssueCode.BARCODE_SCIENTIFIC
    if len(barcode) not in _GTIN_LENGTHS or not _DIGITS.fullmatch(barcode):
        return IssueCode.BARCODE_FORMAT
    if int(barcode[-1]) != gtin_check_digit(barcode[:-1]):
        return IssueCode.BARCODE_CHECK_DIGIT
    return None


def check_barcode(code: str | None) -> BarcodeCheck:
    """Classify one barcode value and explain the result."""
    barcode = (code or "").strip()
    problem = barcode_problem(barcode)
    is_gtin = problem in (None, IssueCode.BARCODE_CHECK_DIGIT)
    return BarcodeCheck(
        barcode=barcode or None,
        valid=problem is None,
        gtin_type=f"GTIN-{len(barcode)}" if is_gtin else None,
        expected_check_digit=gtin_check_digit(barcode[:-1]) if is_gtin else None,
        issue_code=problem,
        message=_describe_barcode(barcode, problem),
    )


def _describe_barcode(barcode: str, problem: IssueCode | None) -> str:
    match problem:
        case None:
            return f"Geçerli GTIN-{len(barcode)} barkodu."
        case IssueCode.MISSING_BARCODE:
            return "Barkod boş. Ürün kartındaki GTIN değerini ekleyin."
        case IssueCode.BARCODE_SCIENTIFIC:
            return (
                "Barkod bilimsel gösterime çevrilmiş, son haneleri kaybolmuş. "
                "Excel'de sütunu Metin yapıp veriyi kaynaktan yeniden aktarın."
            )
        case IssueCode.BARCODE_CHECK_DIGIT:
            return (
                f"GTIN-{len(barcode)} kontrol hanesi yanlış: son hane {barcode[-1]}, olması "
                f"gereken {gtin_check_digit(barcode[:-1])}. Barkodu etiketten yeniden okutun."
            )
        case _:
            is_number = _DIGITS.fullmatch(barcode)
            reason = f"{len(barcode)} haneli" if is_number else "rakam dışında karakter içeriyor"
            return (
                f"GTIN değil, {reason}. GTIN 8, 12, 13 veya 14 haneli bir sayıdır. "
                "Dahili kodsa sorun değil, değilse düzeltin."
            )


def validate_records(records: Sequence[InventoryRecord]) -> list[Issue]:
    """Apply the rules that need only one record at a time."""
    return [issue for record in records for issue in _record_issues(record)]


def _record_issues(record: InventoryRecord) -> Iterator[Issue]:
    problem = barcode_problem(record.barcode)
    if problem is not None:
        message = _describe_barcode(record.barcode or "", problem)
        yield _record_issue(record, problem, message, field="barcode", value=record.barcode)
    if record.quantity < 0:
        quantity = format_quantity(record.quantity)
        yield _record_issue(
            record,
            IssueCode.NEGATIVE_STOCK,
            f"Miktar {quantity} {record.unit}. Stok sıfırın altına düşemez, "
            "eksik giriş veya fazla çıkış kaydını arayın.",
            field="quantity",
            value=quantity,
        )
    elif record.serial_no is not None and record.quantity not in (0, 1):
        quantity = format_quantity(record.quantity)
        yield _record_issue(
            record,
            IssueCode.SERIAL_QUANTITY,
            f"Seri numarası {record.serial_no} için miktar {quantity}. Her seri tek üründür, "
            "miktar 0 veya 1 olmalı.",
            field="quantity",
            value=quantity,
        )


def _record_issue(
    record: InventoryRecord, code: IssueCode, message: str, *, field: str, value: str | None
) -> Issue:
    return Issue.create(
        code,
        message,
        row=record.row,
        line=record.line,
        sku=record.sku,
        field=field,
        value=value,
    )


def schema_text() -> str:
    """Return the bundled XSD, never one from the audited directory."""
    return (sample_data_dir() / "inventory_schema.xsd").read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _compiled_schema() -> etree.XMLSchema:
    return etree.XMLSchema(etree.fromstring(schema_text().encode()))


def start_line(element: etree._Element) -> int:
    """Physical line of a start tag, also in files longer than 65,535 lines.

    There libxml2 can only tell the line on which the text after the tag ends, so the line
    breaks inside that text are subtracted.
    """
    line: int = element.sourceline
    if line < _LAST_EXACT_LINE:
        return line
    if element.text is None and len(element):
        return start_line(element[0])
    text = element.tail if element.text is None else element.text
    return line - (text or "").count("\n")


def validate_xml_schema(root: etree._Element) -> list[Issue]:
    """Validate a migration document, at most one issue per element path.

    Every Item is validated on its own. In a whole-document run libxml2 stops at the first
    foreign element, and building error paths takes quadratic time (minutes for 100,000 rows).
    """
    with _SCHEMA_LOCK:
        schema = _compiled_schema()
        issues = _root_issues(schema, root)
        for row, item in enumerate(root.iterchildren(ITEM_TAG), start=1):
            if not schema.validate(item):
                issues.extend(_item_issues(row, item, schema.error_log))
    return issues


def _root_issues(schema: etree.XMLSchema, root: etree._Element) -> list[Issue]:
    """Check the root's attributes, loose text and foreign children."""
    shell = etree.Element(root.tag, dict(root.attrib))
    shell.text = "".join(root.xpath("text()", smart_strings=False))
    issues = []
    if not schema.validate(shell):
        attribute, message = _describe_root_error(schema.error_log[0])
        issues.append(
            Issue.create(
                IssueCode.XML_SCHEMA,
                message,
                line=root.sourceline,
                field=attribute,
                value=root.get(attribute) if attribute else None,
            )
        )
    issues.extend(
        Issue.create(
            IssueCode.XML_SCHEMA,
            f"{ROOT_TAG} altında yalnız {ITEM_TAG} bulunabilir, "
            f"'{safe_text(child.tag, max_length=80)}' elemanı okunmadı.",
            line=start_line(child),
            field=child.tag,
        )
        for child in root.iterchildren(etree.Element)
        if child.tag != ITEM_TAG
    )
    return issues


def _describe_root_error(error: etree._LogEntry) -> tuple[str | None, str]:
    match = _ATTRIBUTE_IN_ERROR.search(error.message)
    if match is None:
        return None, f"{ROOT_TAG} içinde kayıtların dışında düz metin var, metni silin."
    attribute = match.group(1)
    name = safe_text(attribute, max_length=80)
    if error.type_name == "SCHEMAV_CVC_COMPLEX_TYPE_4":
        return attribute, f"{ROOT_TAG} elemanında zorunlu {name} özniteliği eksik."
    if error.type_name == "SCHEMAV_CVC_DATATYPE_VALID_1_2_1":
        return attribute, f"{name} özniteliği tarih ve saat olmalı, örneğin 2026-01-31T09:00:00."
    return attribute, f"{ROOT_TAG} elemanında {name} özniteliği tanımlı değil, silin."


def _item_issues(row: int, item: etree._Element, errors: etree._ListErrorLog) -> Iterator[Issue]:
    seen: set[str] = set()
    for error in errors:
        if error.path in seen:
            continue
        seen.add(error.path)
        field, message, value = _describe_item_error(item, error)
        yield Issue.create(
            IssueCode.XML_SCHEMA,
            message,
            row=row,
            line=error.line if error.line < _LAST_EXACT_LINE else start_line(item),
            sku=(item.findtext("Sku") or "").strip() or None,
            field=field,
            value=value,
        )


def _describe_item_error(
    item: etree._Element, error: etree._LogEntry
) -> tuple[str | None, str, str | None]:
    match = _ELEMENT_IN_ERROR.match(error.message)
    tag = match.group(1) if match else ITEM_TAG
    name = safe_text(tag, max_length=80)
    field = XML_FIELDS.get(tag, tag)
    is_attribute = _ATTRIBUTE_IN_ERROR.search(error.message) is not None
    if error.type_name == "SCHEMAV_CVC_DATATYPE_VALID_1_2_1" and not is_attribute:
        value = item.findtext(tag)
        return (
            field,
            f"{name} sayı olarak okunamadı: '{safe_text(value, max_length=40)}'. "
            "Rakamla yazın, ondalık ayırıcı nokta olsun (örnek: 12.5).",
            value,
        )
    if error.type_name == "SCHEMAV_ELEMENT_CONTENT":
        return _describe_structure_error(item, field, name)
    return field, f"{name} elemanında şemada olmayan öznitelik, metin veya alt eleman var.", None


def _describe_structure_error(item: etree._Element, field: str, name: str) -> tuple[str, str, None]:
    missing = [tag for tag in XML_FIELDS if tag not in _OPTIONAL_TAGS and item.find(tag) is None]
    if missing:
        return (
            XML_FIELDS[missing[0]],
            f"Zorunlu eleman eksik: {', '.join(missing)}. Kaynak sistemde alanı doldurup "
            "dosyayı yeniden aktarın.",
            None,
        )
    return (
        field,
        f"{name} elemanı fazla veya yanlış sırada. Beklenen sıra: {', '.join(XML_FIELDS)}.",
        None,
    )
