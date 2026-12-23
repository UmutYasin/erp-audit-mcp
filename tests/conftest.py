"""Shared factories. Tests build their input files in tmp_path, hostile ones are not committed."""

from __future__ import annotations

import csv
import os
import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import pytest

# Rich reads the width once, when a console is created. A fixed width keeps table cells on one line.
os.environ["COLUMNS"] = "240"

from erp_audit.core.models import AuditReport, InventoryRecord
from erp_audit.core.service import AuditService

Row = dict[str, str]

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
OPTIONAL_COLUMNS = ("barcode", "lot_no", "serial_no")
XML_TAGS = {
    "sku": "Sku",
    "barcode": "Barcode",
    "name": "Name",
    "unit": "Unit",
    "warehouse": "Warehouse",
    "quantity": "Quantity",
    "critical_level": "CriticalLevel",
    "lot_no": "LotNo",
    "serial_no": "SerialNo",
}
XML_ROOT = '<InventoryMigration sourceSystem="TEST" exportedAt="2026-01-15T08:30:00">'


@pytest.fixture(scope="session")
def data_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "data"


@pytest.fixture(scope="session")
def ean13() -> Callable[[int], str]:
    """Valid, distinct GTIN-13 codes, computed without the code under test."""

    def build(number: int) -> str:
        body = f"869{number:09d}"
        total = sum(int(digit) * (3 if index % 2 else 1) for index, digit in enumerate(body))
        return body + str(-total % 10)

    return build


@pytest.fixture(scope="session")
def make_row(ean13: Callable[[int], str]) -> Callable[..., Row]:
    """A row without findings; `number` makes its SKU and barcode unique."""

    def build(number: int = 1, **overrides: str) -> Row:
        row = {
            "sku": f"SKU-{number}",
            "barcode": ean13(number),
            "name": f"Ürün {number}",
            "unit": "ADET",
            "warehouse": "MERKEZ",
            "quantity": "10",
            "critical_level": "0",
            "lot_no": "",
            "serial_no": "",
        }
        return {**row, **overrides}

    return build


@pytest.fixture(scope="session")
def make_records(make_row: Callable[..., Row]) -> Callable[..., list[InventoryRecord]]:
    """One record per override dictionary, numbered from 1."""

    def build(*overrides: dict[str, str]) -> list[InventoryRecord]:
        return [
            InventoryRecord(row=number, **make_row(number, **changes))
            for number, changes in enumerate(overrides, start=1)
        ]

    return build


@pytest.fixture
def write_csv(tmp_path: Path) -> Callable[..., Path]:
    def write(
        rows: Sequence[Row],
        *,
        path: Path | None = None,
        columns: Sequence[str] = COLUMNS,
        delimiter: str = ",",
        encoding: str = "utf-8",
    ) -> Path:
        target = path or tmp_path / "stock.csv"
        with target.open("w", encoding=encoding, newline="") as stream:
            writer = csv.writer(stream, delimiter=delimiter, lineterminator="\n")
            writer.writerow(columns)
            writer.writerows([row[column] for column in columns] for row in rows)
        return target

    return write


@pytest.fixture
def write_xml(tmp_path: Path) -> Callable[..., Path]:
    """Writes one Item per physical line, so record N is on line N + 2."""

    def write(
        rows: Sequence[Row],
        *,
        path: Path | None = None,
        root: str = XML_ROOT,
        prolog: str = "",
        order: Sequence[str] = COLUMNS,
        encoding: str = "UTF-8",
    ) -> Path:
        lines = [f'<?xml version="1.0" encoding="{encoding}"?>{prolog}', root]
        for row in rows:
            cells = "".join(
                f"<{XML_TAGS[column]}>{escape(row[column])}</{XML_TAGS[column]}>"
                for column in order
                if column in row and (row[column] or column not in OPTIONAL_COLUMNS)
            )
            lines.append(f"<Item>{cells}</Item>")
        lines.append("</InventoryMigration>")
        target = path or tmp_path / "stock.xml"
        target.write_bytes("\n".join(lines).encode(encoding))
        return target

    return write


@pytest.fixture
def write_db(tmp_path: Path) -> Callable[..., Path]:
    def write(
        rows: Sequence[Row],
        *,
        path: Path | None = None,
        columns: Sequence[str] = COLUMNS,
        table: str = "inventory",
    ) -> Path:
        target = path or tmp_path / "stock.db"
        connection = sqlite3.connect(target)
        try:
            connection.execute(f"CREATE TABLE {table} ({', '.join(columns)})")
            connection.executemany(
                f"INSERT INTO {table} VALUES ({', '.join('?' * len(columns))})",
                [[row[column] or None for column in columns] for row in rows],
            )
            connection.commit()
        finally:
            connection.close()
        return target

    return write


@pytest.fixture
def writers(
    write_csv: Callable[..., Path],
    write_xml: Callable[..., Path],
    write_db: Callable[..., Path],
) -> dict[str, Callable[..., Path]]:
    return {"csv": write_csv, "xml": write_xml, "db": write_db}


@pytest.fixture(scope="session")
def audit() -> Callable[[Path], AuditReport]:
    def run(path: Path) -> AuditReport:
        service, name = AuditService.for_file(path)
        return service.audit(name)

    return run


@pytest.fixture(scope="session")
def codes() -> Callable[[Any], list[tuple[int | None, str]]]:
    """The (row, code) pairs of a report or of a list of issues, in their original order."""

    def extract(source: Any) -> list[tuple[int | None, str]]:
        issues = source.issues if isinstance(source, AuditReport) else source
        return [(issue.row, issue.code.value) for issue in issues]

    return extract
