"""Sample data contract (ARCHITECTURE.md, section 7), duplicate and stock analysis, reports."""

from __future__ import annotations

from decimal import Decimal

import pytest

from erp_audit.core.errors import InvalidArgumentError
from erp_audit.core.inventory import (
    duplicate_issues,
    find_duplicates,
    find_stock_alerts,
    stock_issues,
)
from erp_audit.core.loaders import load_dataset
from erp_audit.core.models import AuditReport, DuplicateKind, StockStatus
from erp_audit.core.reporting import format_quantity, to_json, to_markdown
from erp_audit.core.service import AuditService

XML_ISSUES = [
    (2, "missing_barcode", ()),
    (3, "barcode_check_digit", ()),
    (4, "xml_schema", ()),
    (5, "below_critical", ()),
    (6, "duplicate_record", (5,)),
    (7, "duplicate_barcode", (1,)),
    (8, "below_critical", ()),
    (9, "out_of_stock", ()),
    (10, "negative_stock", ()),
    (11, "serial_quantity", ()),
    (12, "xml_schema", ()),
    (13, "barcode_scientific", ()),
    (14, "barcode_format", ()),
    (16, "duplicate_serial", (15,)),
]
TABLE_ISSUES = [
    (4, "below_critical", ()),
    (9, "out_of_stock", ()),
    (12, "duplicate_record", (3,)),
    (13, "missing_barcode", ()),
    (15, "invalid_value", ()),
]


# --- Sample data ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("file", "issues", "summary"),
    [
        ("sample_migration.xml", XML_ISSUES, (16, 14, 2, 9, 5)),
        ("sample_inventory.csv", TABLE_ISSUES, (15, 14, 1, 3, 2)),
        ("sample_inventory.db", TABLE_ISSUES, (15, 14, 1, 3, 2)),
    ],
)
def test_sample_findings(data_dir, file, issues, summary):
    report = AuditService.for_data_dir(data_dir).audit(file)
    assert [(i.row, i.code.value, i.related_rows) for i in report.issues] == issues
    actual = report.summary
    assert (
        actual.total_rows,
        actual.parsed_rows,
        actual.rejected_rows,
        actual.errors,
        actual.warnings,
    ) == summary
    assert not actual.passed
    assert sum(actual.by_code.values()) == len(issues)


def test_csv_and_database_hold_the_same_records(data_dir):
    csv_records, db_records = (
        [
            record.model_dump(exclude={"line"})
            for record in load_dataset(data_dir / f"sample_inventory.{suffix}").records
        ]
        for suffix in ("csv", "db")
    )
    assert csv_records == db_records


def test_same_rows_give_the_same_findings_in_every_format(writers, make_row, audit, codes):
    rows = [
        make_row(1, quantity="5", critical_level="9"),
        make_row(2, barcode=""),
        make_row(1, quantity="5", critical_level="9"),
    ]
    results = [codes(audit(write(rows))) for write in writers.values()]
    assert results == [[(1, "below_critical"), (2, "missing_barcode"), (3, "duplicate_record")]] * 3


# --- Duplicates -------------------------------------------------------------------------------


def related(issues):
    """Sorted, because only a finished report promises an order."""
    return sorted((issue.row, issue.code.value, issue.related_rows) for issue in issues)


def test_duplicate_record_points_to_the_first_row(make_records):
    same = {"sku": "A", "barcode": "", "lot_no": "L1"}
    records = make_records(same, {}, same, same)
    assert related(duplicate_issues(records)) == [
        (3, "duplicate_record", (1,)),
        (4, "duplicate_record", (1,)),
    ]
    (group,) = find_duplicates(records)
    assert (group.kind, group.rows, group.skus) == (DuplicateKind.RECORD, (1, 3, 4), ("A",))


@pytest.mark.parametrize(
    "difference",
    [{"sku": "B"}, {"sku": "a"}, {"warehouse": "SUBE"}, {"lot_no": "L2"}, {"serial_no": "SN2"}],
)
def test_any_different_key_field_is_a_different_record(make_records, difference):
    same = {"sku": "A", "barcode": "", "lot_no": "L1", "serial_no": "SN1"}
    assert "duplicate_record" not in [
        issue.code.value for issue in duplicate_issues(make_records(same, {**same, **difference}))
    ]


def test_same_barcode_on_the_same_sku_is_fine(make_records):
    same = {"sku": "A", "barcode": "4006381333931"}
    records = make_records(same, {**same, "warehouse": "SUBE"}, {**same, "lot_no": "L2"})
    assert duplicate_issues(records) == []
    assert find_duplicates(records) == []


def test_shared_barcode_gives_one_finding_per_extra_sku(make_records):
    code = {"barcode": "4006381333931"}
    records = make_records(
        {"sku": "A", **code},
        {"sku": "A", "lot_no": "L2", **code},
        {"sku": "B", **code},
        {"sku": "B", "lot_no": "L2", **code},
        {"sku": "C", **code},
    )
    assert related(duplicate_issues(records)) == [
        (3, "duplicate_barcode", (1,)),
        (5, "duplicate_barcode", (1,)),
    ]
    (group,) = find_duplicates(records)
    assert (group.kind, group.rows) == (DuplicateKind.BARCODE, (1, 2, 3, 4, 5))
    assert set(group.skus) == {"A", "B", "C"}


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("036000291452", "0036000291452", [2]),  # GTIN-12 and the same number as GTIN-13
        ("0036000291452", "00036000291452", [2]),
        ("DAHILI-1", "DAHILI-1", [2]),
        ("DAHILI-1", "DAHILI-2", []),
        ("036000291453", "0036000291453", []),  # wrong check digit: not a GTIN, not padded
    ],
)
def test_barcode_comparison(make_records, first, second, expected):
    records = make_records({"barcode": first}, {"barcode": second})
    assert [issue.row for issue in duplicate_issues(records)] == expected


def test_missing_barcodes_are_not_shared(make_records):
    assert duplicate_issues(make_records({"barcode": ""}, {"barcode": ""})) == []


def test_duplicate_serial_across_warehouses_and_lots(make_records):
    serial = {"sku": "A", "barcode": "", "serial_no": "SN1", "quantity": "1"}
    records = make_records(
        serial,
        {**serial, "warehouse": "SUBE"},
        serial,  # already a duplicate_record
        {**serial, "lot_no": "L2"},
        {**serial, "sku": "B"},  # another product may use the same serial
    )
    assert related(duplicate_issues(records)) == [
        (2, "duplicate_serial", (1,)),
        (3, "duplicate_record", (1,)),
        (4, "duplicate_serial", (1,)),
    ]
    assert {group.kind for group in find_duplicates(records)} == {
        DuplicateKind.RECORD,
        DuplicateKind.SERIAL,
    }


# --- Stock ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("quantity", "critical_level", "expected"),
    [
        ("50", "50", []),
        ("50.000", "50", []),
        ("49.9999", "50", ["below_critical"]),
        ("0.0001", "50", ["below_critical"]),
        ("0", "50", ["out_of_stock"]),
        ("-3", "50", ["out_of_stock"]),
        ("0", "0", []),
        ("-3", "0", []),
    ],
)
def test_stock_level_edges(make_records, quantity, critical_level, expected):
    records = make_records({"quantity": quantity, "critical_level": critical_level})
    assert [issue.code.value for issue in stock_issues(records)] == expected


def test_total_covers_lots_but_not_warehouses(make_records):
    stock = {"sku": "A", "quantity": "30", "critical_level": "50"}
    lots = make_records({**stock, "lot_no": "L1"}, {**stock, "lot_no": "L2"})
    assert find_stock_alerts(lots) == []
    warehouses = make_records({**stock, "warehouse": "M"}, {**stock, "warehouse": "S"})
    assert related(stock_issues(warehouses)) == [
        (1, "below_critical", ()),
        (2, "below_critical", ()),
    ]


def test_repeated_record_is_counted_once(make_records):
    stock = {"sku": "A", "quantity": "30", "critical_level": "50"}
    (alert,) = find_stock_alerts(make_records(stock, stock))
    assert (alert.quantity, alert.shortage, alert.rows) == (30, 20, (1,))


def test_largest_critical_level_wins(make_records):
    records = make_records(
        {"sku": "A", "lot_no": "L1", "quantity": "20", "critical_level": "10"},
        {"sku": "A", "lot_no": "L2", "quantity": "30", "critical_level": "100"},
        {"sku": "A", "lot_no": "L3", "quantity": "5", "critical_level": "0"},
    )
    (alert,) = find_stock_alerts(records)
    assert (alert.quantity, alert.critical_level, alert.shortage) == (55, 100, 45)
    assert (alert.status, alert.rows) == (StockStatus.BELOW_CRITICAL, (1, 2, 3))
    assert related(stock_issues(records)) == [(1, "below_critical", (2, 3))]


def test_sku_and_warehouse_are_case_sensitive(make_records):
    stock = {"sku": "abc", "warehouse": "Merkez", "quantity": "5", "critical_level": "10"}
    records = make_records(stock, {**stock, "sku": "ABC"}, {**stock, "warehouse": "MERKEZ"})
    assert len(find_stock_alerts(records)) == 3


# --- Service ----------------------------------------------------------------------------------


def test_warehouse_filter(write_csv, make_row):
    stock = {"quantity": "1", "critical_level": "5"}
    path = write_csv([make_row(1, **stock), make_row(2, warehouse="SUBE", **stock)])
    service, name = AuditService.for_file(path)
    assert [alert.sku for alert in service.stock_alerts(name)] == ["SKU-1", "SKU-2"]
    assert [alert.sku for alert in service.stock_alerts(name, "SUBE")] == ["SKU-2"]
    # An empty answer to a misspelt warehouse would look like "no shortage".
    with pytest.raises(InvalidArgumentError):
        service.stock_alerts(name, "sube")


@pytest.mark.parametrize("query", ["Sku-2", "sku-2", "barcode"])
def test_lookup_ignores_case_and_accepts_barcodes(write_csv, make_row, ean13, query):
    path = write_csv([make_row(1), make_row(2, quantity="-1"), make_row(20)])
    service, name = AuditService.for_file(path)
    result = service.lookup(name, ean13(2) if query == "barcode" else query)
    assert [record.sku for record in result.records] == ["SKU-2"]
    assert [issue.code.value for issue in result.issues] == ["negative_stock"]


def test_summary_and_order(write_xml, make_row, audit, codes):
    root = '<InventoryMigration sourceSystem="T" exportedAt="2026-01-15T08:30:00" extra="1">'
    bad = make_row(1, barcode="", quantity="-1", critical_level="5")
    rows = [bad, make_row(2, barcode="X"), bad]
    report = audit(write_xml(rows, root=root))
    assert codes(report) == [
        (None, "xml_schema"),
        (1, "missing_barcode"),
        (1, "negative_stock"),
        (1, "out_of_stock"),
        (2, "barcode_format"),
        (3, "missing_barcode"),
        (3, "duplicate_record"),
        (3, "negative_stock"),
    ]
    assert (report.summary.errors, report.summary.warnings) == (6, 2)


def test_warnings_alone_pass(write_csv, make_row, audit):
    report = audit(write_csv([make_row(barcode="DAHILI-1")]))
    assert (report.summary.warnings, report.summary.passed) == (1, True)


# --- Reports ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("30.000", "30"),
        ("12.50", "12.5"),
        ("100", "100"),
        ("1E+3", "1000"),
        ("0.0001", "0.0001"),
        ("0.000", "0"),
        ("-5.0", "-5"),
    ],
)
def test_format_quantity(value, text):
    assert format_quantity(Decimal(value)) == text


def test_json_report_round_trips_without_escapes(write_csv, make_row, audit):
    report = audit(write_csv([make_row(sku="ŞİŞE-ığ", barcode="")]))
    text = to_json(report)
    assert AuditReport.model_validate_json(text) == report
    assert "ŞİŞE-ığ" in text
    assert "\n" in text


def test_markdown_report_limits_the_issue_list(data_dir):
    report = AuditService.for_data_dir(data_dir).audit("sample_migration.xml")
    full, short = to_markdown(report), to_markdown(report, max_issues=1)
    hidden = {issue.sku for issue in report.issues[1:] if issue.sku} - {report.issues[0].sku}
    assert hidden
    assert all(sku in full for sku in hidden)
    assert not any(sku in short for sku in hidden)
