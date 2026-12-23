"""Barcode rules, row rules, the XML schema and the three loaders."""

from __future__ import annotations

import sqlite3
import unicodedata

import pytest
from lxml import etree

from erp_audit.core.columns import ALIASES, match_columns
from erp_audit.core.errors import DataFormatError
from erp_audit.core.loaders import load_dataset
from erp_audit.core.models import IssueCode, SourceFormat
from erp_audit.core.validators import (
    check_barcode,
    gtin_check_digit,
    schema_text,
    validate_records,
    validate_xml_schema,
)

XML_ROOT = '<InventoryMigration sourceSystem="TEST" exportedAt="2026-01-15T08:30:00">'
REQUIRED_COLUMNS = ("sku", "name", "unit", "warehouse", "quantity", "critical_level")
COLUMNS = (
    "sku",
    "barcode",
    "name",
    "unit",
    "warehouse",
    "quantity",
    "critical_level",
    "lot_no",
    "serial_no",
)


# --- Barcodes ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "digit"),
    [
        ("9638507", 4),
        ("03600029145", 2),
        ("400638133393", 1),
        ("1061414154321", 9),
        ("869000000005", 0),
    ],
)
def test_gtin_check_digit(body, digit):
    assert gtin_check_digit(body) == digit


@pytest.mark.parametrize(
    ("code", "gtin_type"),
    [
        ("96385074", "GTIN-8"),
        ("036000291452", "GTIN-12"),
        ("4006381333931", "GTIN-13"),
        ("8690000000050", "GTIN-13"),
        ("10614141543219", "GTIN-14"),
    ],
)
def test_valid_gtin(code, gtin_type):
    check = check_barcode(code)
    assert (check.valid, check.gtin_type, check.issue_code) == (True, gtin_type, None)


@pytest.mark.parametrize("digit", [0, 2, 3, 4, 5, 6, 7, 8, 9])
def test_every_wrong_check_digit_is_found(digit):
    check = check_barcode(f"400638133393{digit}")
    assert not check.valid
    assert check.issue_code is IssueCode.BARCODE_CHECK_DIGIT
    assert check.expected_check_digit == 1


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (None, IssueCode.MISSING_BARCODE),
        ("", IssueCode.MISSING_BARCODE),
        ("8,69052E+12", IssueCode.BARCODE_SCIENTIFIC),
        ("8.69052E+12", IssueCode.BARCODE_SCIENTIFIC),
        ("8,69052e+12", IssueCode.BARCODE_SCIENTIFIC),
        ("DAHILI-0042", IssueCode.BARCODE_FORMAT),
        ("1234567", IssueCode.BARCODE_FORMAT),
        ("123456789012345", IssueCode.BARCODE_FORMAT),
        ("400638133393X", IssueCode.BARCODE_FORMAT),
        ("4006381-333931", IssueCode.BARCODE_FORMAT),
        # The same valid GTIN in Arabic-Indic and full-width digits: str.isdigit() accepts both.
        ("٤٠٠٦٣٨١٣٣٣٩٣١", IssueCode.BARCODE_FORMAT),
        ("４００６３８１３３３９３１", IssueCode.BARCODE_FORMAT),
    ],
)
def test_invalid_barcode(code, expected):
    check = check_barcode(code)
    assert (check.valid, check.issue_code) == (False, expected)
    assert check.message


# --- Row rules --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, []),
        ({"quantity": "0"}, []),
        ({"barcode": ""}, ["missing_barcode"]),
        ({"barcode": "8,69052E+12"}, ["barcode_scientific"]),
        ({"barcode": "4006381333932"}, ["barcode_check_digit"]),
        ({"barcode": "DAHILI-0042"}, ["barcode_format"]),
        ({"quantity": "-0.5"}, ["negative_stock"]),
        ({"serial_no": "SN1", "quantity": "0"}, []),
        ({"serial_no": "SN1", "quantity": "1"}, []),
        ({"serial_no": "SN1", "quantity": "1.000"}, []),
        ({"serial_no": "SN1", "quantity": "2"}, ["serial_quantity"]),
        ({"serial_no": "SN1", "quantity": "0.5"}, ["serial_quantity"]),
        ({"serial_no": "SN1", "quantity": "-1"}, ["negative_stock"]),
    ],
)
def test_row_rules(make_records, codes, changes, expected):
    issues = validate_records(make_records(changes))
    assert codes(issues) == [(1, code) for code in expected]


# --- XML schema -------------------------------------------------------------------------------


def test_schema_text_is_the_published_schema(data_dir):
    published = (data_dir / "inventory_schema.xsd").read_text(encoding="utf-8")
    assert schema_text().splitlines() == published.splitlines()
    etree.XMLSchema(etree.fromstring(schema_text().encode()))


def test_validate_xml_schema_on_the_sample(data_dir, codes):
    root = etree.parse(data_dir / "sample_migration.xml").getroot()
    assert codes(validate_xml_schema(root)) == [(4, "xml_schema"), (12, "xml_schema")]


@pytest.mark.parametrize("column", REQUIRED_COLUMNS)
def test_missing_xml_element(write_xml, make_row, audit, codes, column):
    incomplete = make_row(2)
    del incomplete[column]
    report = audit(write_xml([make_row(1), incomplete, make_row(3)]))
    assert codes(report) == [(2, "xml_schema")]
    assert (report.summary.parsed_rows, report.summary.rejected_rows) == (2, 1)


def test_only_optional_xml_elements_missing_is_clean(write_xml, make_row, audit):
    assert audit(write_xml([make_row()])).issues == ()


def test_wrong_element_order(write_xml, make_row, audit, codes):
    path = write_xml([make_row()], order=("name", "sku", *REQUIRED_COLUMNS[2:]))
    assert set(codes(audit(path))) == {(1, "xml_schema")}


def test_unknown_xml_element(write_xml, make_row, audit, codes):
    path = write_xml([make_row()])
    text = path.read_text(encoding="utf-8").replace("</Item>", "<Color>red</Color></Item>")
    path.write_text(text, encoding="utf-8")
    assert codes(audit(path)) == [(1, "xml_schema")]


def test_one_finding_per_element_path(write_xml, make_row, audit, codes):
    """libxml2 reports a bad value twice (facet and type), two bad elements are two findings."""
    path = write_xml([make_row(quantity="on iki", critical_level="beş")])
    assert codes(audit(path)) == [(1, "xml_schema"), (1, "xml_schema")]


def test_single_item_is_row_one(write_xml, make_row, audit, codes):
    """With a single Item the libxml2 path carries no [1] index."""
    report = audit(write_xml([make_row(quantity="12,50")]))
    assert codes(report) == [(1, "xml_schema")]
    assert report.issues[0].line == 3


def test_xml_rows_and_lines(write_xml, make_row, audit):
    report = audit(write_xml([make_row(1), make_row(2, barcode=""), make_row(3, quantity="x")]))
    assert [(issue.row, issue.line) for issue in report.issues] == [(2, 4), (3, 5)]


def test_schema_valid_but_untrusted_text_is_rejected_once(write_xml, make_row, audit):
    report = audit(write_xml([make_row(sku="SKU\u200b1")]))
    assert report.summary.rejected_rows == 1
    assert len(report.issues) == 1
    assert "\u200b" not in report.issues[0].model_dump_json()


def test_xml_declared_encoding(write_xml, make_row):
    dataset = load_dataset(write_xml([make_row(name="Çuval şığ")], encoding="windows-1254"))
    assert dataset.records[0].name == "Çuval şığ"


@pytest.mark.parametrize(
    "content",
    [b"", b"not xml", b"<InventoryMigration><Item></InventoryMigration>", b"<a>\xff\xfe</a>"],
    ids=["empty", "text", "unclosed", "bad-bytes"],
)
def test_malformed_xml(tmp_path, content):
    path = tmp_path / "broken.xml"
    path.write_bytes(content)
    with pytest.raises(DataFormatError):
        load_dataset(path)


@pytest.mark.parametrize(
    ("tag", "attributes"),
    [("Inventory", ""), ("InventoryMigration", ' xmlns="urn:erp"')],
    ids=["name", "namespace"],
)
def test_unexpected_xml_root(tmp_path, tag, attributes):
    path = tmp_path / "root.xml"
    path.write_text(f"<{tag}{attributes}></{tag}>", encoding="utf-8")
    with pytest.raises(DataFormatError):
        load_dataset(path)


def test_foreign_element_does_not_hide_the_items(write_xml, make_row, audit, codes):
    path = write_xml([make_row(1), make_row(2, barcode="")])
    text = path.read_text(encoding="utf-8").replace(XML_ROOT, f"{XML_ROOT}<Note>x</Note>")
    path.write_text(text, encoding="utf-8")
    report = audit(path)
    assert codes(report) == [(None, "xml_schema"), (2, "missing_barcode")]
    assert report.summary.parsed_rows == 2


# --- CSV loader -------------------------------------------------------------------------------


def test_semicolon_and_cp1254(write_csv, make_row):
    path = write_csv([make_row(name="Ağır İş Eldiveni şçöüı")], delimiter=";", encoding="cp1254")
    dataset = load_dataset(path)
    assert dataset.records[0].name == "Ağır İş Eldiveni şçöüı"
    assert (dataset.source, dataset.format, dataset.total_rows) == (
        "stock.csv",
        SourceFormat.CSV,
        1,
    )


@pytest.mark.parametrize("delimiter", [",", ";"])
def test_utf8_bom(write_csv, make_row, delimiter):
    path = write_csv([make_row()], delimiter=delimiter, encoding="utf-8-sig")
    assert load_dataset(path).records[0].sku == "SKU-1"


def test_free_column_order(write_csv, make_row):
    columns = ("critical_level", "quantity", "warehouse", "unit", "name", "barcode", "sku")
    record = load_dataset(write_csv([make_row()], columns=columns)).records[0]
    assert (record.sku, record.quantity, record.critical_level) == ("SKU-1", 10, 0)


def test_optional_columns_may_be_absent(write_csv, make_row, audit, codes):
    path = write_csv([make_row()], columns=REQUIRED_COLUMNS)
    assert codes(audit(path)) == [(1, "missing_barcode")]


@pytest.mark.parametrize("column", REQUIRED_COLUMNS)
def test_missing_required_column(write_csv, make_row, column):
    columns = [name for name in REQUIRED_COLUMNS if name != column]
    with pytest.raises(DataFormatError):
        load_dataset(write_csv([make_row()], columns=columns))


TURKISH_HEADER = (
    "Stok Kodu",
    "Barkod",
    "Stok Adı",
    "Birim",
    "Depo",
    "Miktar",
    "Kritik Seviye",
    "Lot No",
    "Seri No",
)


def replace_header(path, header, delimiter=","):
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([delimiter.join(header), *lines[1:]]), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "change",
    [
        str,
        lambda name: name.replace("i", "İ").replace("ı", "I").upper(),
        lambda name: name.lower().replace(" ", "_"),
        lambda name: f"  {name}. ",
        lambda name: unicodedata.normalize("NFD", name),
        lambda name: name.translate(str.maketrans("ıöüşçğ", "iouscg")),
    ],
    ids=["plain", "upper", "underscore", "punctuation", "decomposed", "ascii"],
)
def test_turkish_header(write_csv, make_row, change):
    row = make_row(lot_no="L1", serial_no="S1", quantity="1")
    expected = load_dataset(write_csv([row])).records
    path = replace_header(write_csv([row]), [change(name) for name in TURKISH_HEADER])
    assert load_dataset(path).records == expected


@pytest.mark.parametrize(
    ("field", "header"), [(field, name) for field in ALIASES for name in ALIASES[field]]
)
def test_every_alias_is_matched_to_its_field(field, header):
    names = [header if name == field else name for name in ALIASES]
    assert match_columns(names)[field] == names.index(header)


def test_canonical_name_wins_over_an_alias(write_csv, make_row):
    path = write_csv([make_row(lot_no="ignored")])
    header = ["Stok Kodu" if name == "lot_no" else name for name in COLUMNS]
    assert load_dataset(replace_header(path, header)).records[0].sku == "SKU-1"


@pytest.mark.parametrize(
    ("replaced", "named"),
    [
        ({"warehouse": "Depo Kodu", "lot_no": "Depo Adı"}, ("Depo Kodu", "Depo Adı")),
        ({"lot_no": "quantity"}, ("quantity",)),
    ],
    ids=["aliases", "canonical"],
)
def test_ambiguous_columns_are_named(write_csv, make_row, replaced, named):
    header = [replaced.get(name, name) for name in COLUMNS]
    with pytest.raises(DataFormatError) as error:
        load_dataset(replace_header(write_csv([make_row()]), header))
    assert all(name in str(error.value) for name in named)


def test_missing_column_message_offers_the_turkish_name(write_csv, make_row):
    columns = [name for name in REQUIRED_COLUMNS if name != "quantity"]
    with pytest.raises(DataFormatError, match=r"eksik: quantity \('Miktar'\)\."):
        load_dataset(write_csv([make_row()], columns=columns))


def test_multi_line_field_keeps_rows_and_lines(write_csv, make_row, audit, codes):
    rows = [make_row(1, name="Vida\nM8"), make_row(2, barcode=""), make_row(3, barcode="")]
    report = audit(write_csv(rows))
    assert codes(report) == [(1, "invalid_value"), (2, "missing_barcode"), (3, "missing_barcode")]
    # Header on line 1, record 1 on lines 2 and 3.
    assert [issue.line for issue in report.issues[1:]] == [4, 5]
    assert report.issues[0].line in {2, 3}


@pytest.mark.parametrize("change", [",fazla", None], ids=["too-many", "too-few"])
def test_wrong_column_count(write_csv, make_row, audit, codes, change):
    path = write_csv([make_row(1), make_row(2), make_row(3)])
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[2] = lines[2] + change if change else lines[2].rsplit(",", 3)[0]
    path.write_text("\n".join(lines), encoding="utf-8")
    report = audit(path)
    assert codes(report) == [(2, "invalid_value")]
    assert (report.summary.total_rows, report.summary.parsed_rows) == (3, 2)


@pytest.mark.parametrize(
    "quantity",
    ["12,50", "1.234,50", "1,234.50", "1 000", "on iki", "", "NaN", "Infinity", "12.34567"],
)
def test_quantity_is_never_guessed(write_csv, make_row, audit, codes, quantity):
    path = write_csv([make_row(1), make_row(2, quantity=quantity)], delimiter=";")
    assert codes(audit(path)) == [(2, "invalid_value")]


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("sku", ""),
        ("name", "  "),
        ("warehouse", ""),
        ("critical_level", "-1"),
        ("sku", "SKU\u202e1"),
        ("barcode", "4006381\u200b333931"),
        ("sku", "S" * 65),
    ],
)
def test_invalid_field(write_csv, make_row, audit, codes, column, value):
    report = audit(write_csv([make_row(**{column: value})]))
    assert codes(report) == [(1, "invalid_value")]


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"sku;\x81\x8d\n",
        "sku,name,unit,warehouse,quantity,critical_level\n".encode("utf-16"),
        b"sku,name,unit,warehouse,quantity,critical_level\n" + b"x" * 200_000 + b",a,b,c,1,1\n",
    ],
    ids=["empty", "undecodable", "utf-16", "oversized-field"],
)
def test_unreadable_csv_never_leaks_a_raw_exception(tmp_path, content):
    path = tmp_path / "broken.csv"
    path.write_bytes(content)
    try:
        dataset = load_dataset(path)
    except DataFormatError:
        return
    # Rejecting only the oversized row is an equally valid answer.
    assert dataset.records == ()
    assert [issue.code for issue in dataset.issues] == [IssueCode.INVALID_VALUE]


# --- SQLite loader ----------------------------------------------------------------------------


def test_sqlite_path_with_special_characters(tmp_path, write_db, make_row):
    folder = tmp_path / "Şube #1 %41 dosyaları"
    folder.mkdir()
    dataset = load_dataset(write_db([make_row()], path=folder / "ığ stok #2 100%.db"))
    assert [record.sku for record in dataset.records] == ["SKU-1"]
    assert (dataset.format, dataset.records[0].line) == (SourceFormat.SQLITE, None)


def test_sqlite_rows_follow_rowid(tmp_path):
    path = tmp_path / "order.db"
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE inventory (sku, barcode, name, unit, warehouse, quantity, critical_level,"
        " lot_no, serial_no)"
    )
    for rowid in (30, 10, 20):
        connection.execute(
            "INSERT INTO inventory (rowid, sku, name, unit, warehouse, quantity, critical_level)"
            " VALUES (?, ?, 'Ürün', 'ADET', 'MERKEZ', 1, 0)",
            (rowid, f"SKU-{rowid}"),
        )
    connection.commit()
    connection.close()
    records = load_dataset(path).records
    assert [(record.row, record.sku) for record in records] == [
        (1, "SKU-10"),
        (2, "SKU-20"),
        (3, "SKU-30"),
    ]


def test_sqlite_storage_classes(tmp_path, audit, codes):
    path = tmp_path / "types.db"
    connection = sqlite3.connect(path)
    connection.execute(f"CREATE TABLE inventory ({', '.join(REQUIRED_COLUMNS)}, barcode)")
    connection.executemany(
        "INSERT INTO inventory VALUES (?, 'Ürün', 'ADET', 'MERKEZ', ?, ?, ?)",
        [("REAL", 12.5, 0, 4006381333931), ("BLOB", b"5", 0, "96385074")],
    )
    connection.commit()
    connection.close()
    (record,) = load_dataset(path).records
    assert (str(record.quantity), record.barcode) == ("12.5", "4006381333931")
    assert codes(audit(path)) == [(2, "invalid_value")]


def test_sqlite_null_quantity(write_db, make_row, audit, codes):
    assert codes(audit(write_db([make_row(1), make_row(2, quantity="")]))) == [(2, "invalid_value")]


def test_sqlite_without_inventory_table(write_db, make_row):
    with pytest.raises(DataFormatError):
        load_dataset(write_db([make_row()], table="stock"))


def test_sqlite_turkish_columns(write_db, make_row):
    path = write_db([make_row()])
    expected = load_dataset(path).records
    connection = sqlite3.connect(path)
    for old, new in zip(COLUMNS, TURKISH_HEADER, strict=True):
        connection.execute(f'ALTER TABLE inventory RENAME COLUMN {old} TO "{new}"')
    connection.close()
    assert load_dataset(path).records == expected


def test_sqlite_column_name_is_quoted(tmp_path):
    path = tmp_path / "quoted.db"
    connection = sqlite3.connect(path)
    # Punctuation is ignored when matching, so this name counts as "Miktar".
    connection.execute(
        'CREATE TABLE inventory (sku, name, unit, warehouse, """Miktar"";--", critical_level)'
    )
    connection.execute("INSERT INTO inventory VALUES ('A', 'Ürün', 'ADET', 'MERKEZ', 7, 0)")
    connection.commit()
    connection.close()
    assert [record.quantity for record in load_dataset(path).records] == [7]


def test_sqlite_missing_column(write_db, make_row):
    with pytest.raises(DataFormatError):
        load_dataset(write_db([make_row()], columns=REQUIRED_COLUMNS[:-1]))


@pytest.mark.parametrize("kind", ["csv", "xml", "db"])
def test_file_without_records_does_not_pass(writers, kind):
    # Otherwise an export that produced nothing would be reported as clean.
    with pytest.raises(DataFormatError, match="kayıt yok"):
        load_dataset(writers[kind]([]))


@pytest.mark.parametrize("content", [b"", b"not a database" * 100], ids=["empty", "garbage"])
def test_sqlite_corrupt_file(tmp_path, content):
    path = tmp_path / "broken.db"
    path.write_bytes(content)
    with pytest.raises(DataFormatError):
        load_dataset(path)
