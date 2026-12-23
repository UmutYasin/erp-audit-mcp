"""Rules that compare records with each other: duplicates and stock levels."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Hashable, Iterator, Sequence
from decimal import Decimal

from erp_audit.core.models import (
    DuplicateGroup,
    DuplicateKind,
    InventoryRecord,
    Issue,
    IssueCode,
    StockAlert,
    StockStatus,
)
from erp_audit.core.reporting import format_quantity
from erp_audit.core.validators import barcode_problem

_STOCK_CODES = {
    StockStatus.OUT_OF_STOCK: IssueCode.OUT_OF_STOCK,
    StockStatus.BELOW_CRITICAL: IssueCode.BELOW_CRITICAL,
}


def find_duplicates(records: Sequence[InventoryRecord]) -> list[DuplicateGroup]:
    """Group repeated records, barcodes shared by several SKUs and repeated serials."""
    return [
        DuplicateGroup(
            kind=kind,
            key=_describe_key(kind, group[0]),
            rows=tuple(record.row for record in group),
            skus=tuple(dict.fromkeys(record.sku for record in group)),
        )
        for kind, groups in (
            (DuplicateKind.RECORD, _repeated_records(records)),
            (DuplicateKind.BARCODE, _shared_barcodes(records)),
            (DuplicateKind.SERIAL, _repeated_serials(records)),
        )
        for group in groups
    ]


def duplicate_issues(records: Sequence[InventoryRecord]) -> list[Issue]:
    return [
        *_repeated_record_issues(records),
        *_shared_barcode_issues(records),
        *_repeated_serial_issues(records),
    ]


def find_stock_alerts(records: Sequence[InventoryRecord]) -> list[StockAlert]:
    """Compare each (sku, warehouse) total with its critical level, largest shortage first."""
    groups = _group(_without_repeats(records), lambda record: (record.sku, record.warehouse))
    alerts = [alert for group in groups if (alert := _stock_alert(group)) is not None]
    return sorted(alerts, key=lambda alert: (-alert.shortage, alert.sku, alert.warehouse))


def stock_issues(records: Sequence[InventoryRecord]) -> list[Issue]:
    lines = {record.row: record.line for record in records}
    return [
        Issue.create(
            _STOCK_CODES[alert.status],
            _describe_alert(alert),
            row=alert.rows[0],
            line=lines[alert.rows[0]],
            sku=alert.sku,
            field="quantity",
            value=format_quantity(alert.quantity),
            related_rows=alert.rows[1:],
        )
        for alert in find_stock_alerts(records)
    ]


def _group(
    records: Sequence[InventoryRecord], key: Callable[[InventoryRecord], Hashable | None]
) -> list[list[InventoryRecord]]:
    """Group records in file order, leaving out those whose key is None."""
    groups: defaultdict[Hashable, list[InventoryRecord]] = defaultdict(list)
    for record in records:
        value = key(record)
        if value is not None:
            groups[value].append(record)
    return list(groups.values())


def _identity(record: InventoryRecord) -> Hashable:
    return record.sku, record.warehouse, record.lot_no, record.serial_no


def _repeated_records(records: Sequence[InventoryRecord]) -> list[list[InventoryRecord]]:
    return [group for group in _group(records, _identity) if len(group) > 1]


def _without_repeats(records: Sequence[InventoryRecord]) -> list[InventoryRecord]:
    return [group[0] for group in _group(records, _identity)]


def _shared_barcodes(records: Sequence[InventoryRecord]) -> list[list[InventoryRecord]]:
    return [
        group
        for group in _group(records, _comparable_barcode)
        if len({record.sku for record in group}) > 1
    ]


def _comparable_barcode(record: InventoryRecord) -> str | None:
    problem = barcode_problem(record.barcode)
    # Excel cuts different barcodes down to the same text, so equality proves nothing there.
    if record.barcode is None or problem is IssueCode.BARCODE_SCIENTIFIC:
        return None
    return record.barcode.zfill(14) if problem is None else record.barcode


def _repeated_serials(records: Sequence[InventoryRecord]) -> list[list[InventoryRecord]]:
    return [
        group
        for group in _group(
            records, lambda record: (record.sku, record.serial_no) if record.serial_no else None
        )
        if len({_identity(record) for record in group}) > 1
    ]


def _describe_key(kind: DuplicateKind, record: InventoryRecord) -> str:
    if kind is DuplicateKind.BARCODE:
        return record.barcode or ""
    parts = [record.sku]
    if kind is DuplicateKind.RECORD:
        parts.append(record.warehouse)
        if record.lot_no:
            parts.append(f"lot {record.lot_no}")
    if record.serial_no:
        parts.append(f"seri {record.serial_no}")
    return " / ".join(parts)


def _repeated_record_issues(records: Sequence[InventoryRecord]) -> Iterator[Issue]:
    for first, *repeats in _repeated_records(records):
        for record in repeats:
            yield _duplicate_issue(
                IssueCode.DUPLICATE_RECORD,
                f"{first.row}. kayıtla aynı SKU, depo, lot ve seri "
                f"({_describe_key(DuplicateKind.RECORD, record)}). Stok toplamına katılmadı, "
                "fazla kaydı silin.",
                record,
                first,
            )


def _shared_barcode_issues(records: Sequence[InventoryRecord]) -> Iterator[Issue]:
    for group in _shared_barcodes(records):
        first = group[0]
        reported = {first.sku}
        for record in group:
            if record.sku in reported:
                continue
            reported.add(record.sku)
            yield _duplicate_issue(
                IssueCode.DUPLICATE_BARCODE,
                f"Bu barkod {first.row}. kayıttaki {first.sku} ürününde de kullanılmış. "
                "Hangisinin doğru olduğunu etiketten kontrol edin.",
                record,
                first,
                field="barcode",
                value=record.barcode,
            )


def _repeated_serial_issues(records: Sequence[InventoryRecord]) -> Iterator[Issue]:
    kept_rows = {record.row for record in _without_repeats(records)}
    for first, *repeats in _repeated_serials(records):
        for record in repeats:
            if record.row in kept_rows:
                yield _duplicate_issue(
                    IssueCode.DUPLICATE_SERIAL,
                    f"Seri numarası {record.serial_no}, {first.row}. kayıtta "
                    f"{_describe_place(first)} için de var. Bir seri tek yerde bulunabilir, "
                    "eksik transfer kaydını arayın.",
                    record,
                    first,
                    field="serial_no",
                    value=record.serial_no,
                )


def _describe_place(record: InventoryRecord) -> str:
    lot = f", lot {record.lot_no}" if record.lot_no else ""
    return f"{record.warehouse} deposu{lot}"


def _duplicate_issue(
    code: IssueCode,
    message: str,
    record: InventoryRecord,
    first: InventoryRecord,
    *,
    field: str | None = None,
    value: str | None = None,
) -> Issue:
    return Issue.create(
        code,
        message,
        row=record.row,
        line=record.line,
        sku=record.sku,
        field=field,
        value=value,
        related_rows=(first.row,),
    )


def _stock_alert(group: Sequence[InventoryRecord]) -> StockAlert | None:
    quantity = sum((record.quantity for record in group), Decimal(0))
    critical_level = max(record.critical_level for record in group)
    if critical_level == 0 or quantity >= critical_level:
        return None
    first = group[0]
    return StockAlert(
        sku=first.sku,
        name=first.name,
        warehouse=first.warehouse,
        unit=first.unit,
        quantity=quantity,
        critical_level=critical_level,
        shortage=critical_level - quantity,
        status=StockStatus.BELOW_CRITICAL if quantity > 0 else StockStatus.OUT_OF_STOCK,
        rows=tuple(record.row for record in group),
    )


def _describe_alert(alert: StockAlert) -> str:
    quantity = format_quantity(alert.quantity)
    critical_level = format_quantity(alert.critical_level)
    shortage = format_quantity(alert.shortage)
    state = (
        f"stok tükenmiş (toplam {quantity} {alert.unit})"
        if alert.status is StockStatus.OUT_OF_STOCK
        else f"toplam {quantity} {alert.unit} var"
    )
    return (
        f"{alert.warehouse} deposunda {state}, kritik seviye {critical_level}. "
        f"Kritik seviyeye ulaşmak için {shortage} {alert.unit} gerekiyor."
    )
