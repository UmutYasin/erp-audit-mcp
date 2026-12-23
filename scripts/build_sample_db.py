"""Rebuild data/sample_inventory.db from data/sample_inventory.csv.

The same CSV and SQLite version always give the same bytes. Run: python scripts/build_sample_db.py
"""

from __future__ import annotations

import csv
import sqlite3
from contextlib import closing
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
CSV_PATH = DATA_DIR / "sample_inventory.csv"
DB_PATH = DATA_DIR / "sample_inventory.db"

# NUMERIC stores "240" as a number and leaves the deliberately broken "12,50" as text.
CREATE_TABLE = """
CREATE TABLE inventory (
    sku TEXT NOT NULL,
    barcode TEXT,
    name TEXT NOT NULL,
    unit TEXT NOT NULL,
    warehouse TEXT NOT NULL,
    quantity NUMERIC NOT NULL,
    critical_level NUMERIC NOT NULL,
    lot_no TEXT,
    serial_no TEXT
)
"""
INSERT_ROW = """
INSERT INTO inventory VALUES (
    :sku, :barcode, :name, :unit, :warehouse, :quantity, :critical_level, :lot_no, :serial_no
)
"""


def main() -> None:
    with CSV_PATH.open(encoding="utf-8", newline="") as file:
        rows = [
            {column: value or None for column, value in row.items()} for row in csv.DictReader(file)
        ]
    DB_PATH.unlink(missing_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute(CREATE_TABLE)
        connection.executemany(INSERT_ROW, rows)
    print(f"{DB_PATH.name}: {len(rows)} rows")


if __name__ == "__main__":
    main()
