"""Extraction: read the raw CSV files into DataFrames.

Files are read with the csv module rather than pandas.read_csv so that:
  * every value stays a string until the transform step decides how to read it,
  * each row keeps the line number it came from in the file (source_row), and
  * rows with the wrong number of fields are collected, not silently skipped.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from src.logger import get_logger
from src.transform import standardise_column_name

log = get_logger("extract")

RAW_FILES = {
    "customers": "customers_raw.csv",
    "products": "products_raw.csv",
    "orders": "orders_raw.csv",
    "order_details": "order_details_raw.csv",
}

EXPECTED_COLUMNS = {
    "customers": ["customer_id", "first_name", "last_name", "email", "city", "registration_date"],
    "products": ["product_id", "product_name", "category", "price", "stock_quantity"],
    "orders": ["order_id", "customer_id", "order_date", "order_status"],
    "order_details": ["order_detail_id", "order_id", "product_id", "quantity", "unit_price"],
}


class ExtractionError(Exception):
    """The file is missing, unreadable, empty or does not have the expected columns."""


@dataclass
class MalformedRow:
    line_number: int
    field_count: int
    expected_fields: int
    content: str


@dataclass
class ExtractResult:
    table: str
    path: Path
    data: pd.DataFrame                      # standardised column names + source_row
    malformed: list[MalformedRow] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    original_columns: list[str] = field(default_factory=list)
    blank_lines: int = 0


def read_csv_file(path: Path | str, table: str, expected_columns: list[str] | None = None) -> ExtractResult:
    path = Path(path)
    expected = expected_columns if expected_columns is not None else EXPECTED_COLUMNS[table]

    if not path.is_file():
        raise ExtractionError(f"{table}: input file not found: {path}")
    if path.stat().st_size == 0:
        raise ExtractionError(f"{table}: input file is empty: {path}")

    rows: list[list[str]] = []
    sources: list[int] = []
    malformed: list[MalformedRow] = []
    warnings: list[str] = []
    blank_lines = 0

    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(handle)
            try:
                header = next(reader)
            except StopIteration:
                raise ExtractionError(f"{table}: file has no header row: {path}") from None

            columns = [standardise_column_name(name) for name in header]
            if any(not name for name in columns):
                raise ExtractionError(f"{table}: header contains an empty column name: {header}")
            duplicated = sorted({c for c in columns if columns.count(c) > 1})
            if duplicated:
                raise ExtractionError(f"{table}: duplicate column names in header: {duplicated}")
            missing = [c for c in expected if c not in columns]
            if missing:
                raise ExtractionError(f"{table}: missing required column(s) {missing}; found {columns}")
            extra = [c for c in columns if c not in expected]
            if extra:
                warnings.append(f"ignored unexpected column(s): {extra}")

            for row in reader:
                line = reader.line_num
                if not row or all(not cell.strip() for cell in row):
                    blank_lines += 1
                    continue
                if len(row) != len(columns):
                    malformed.append(MalformedRow(line, len(row), len(columns), ",".join(row)))
                    continue
                rows.append(row)
                sources.append(line)
    except UnicodeDecodeError as exc:
        raise ExtractionError(f"{table}: file is not valid UTF-8: {path} ({exc.reason})") from exc
    except csv.Error as exc:
        raise ExtractionError(f"{table}: CSV parsing error in {path}: {exc}") from exc

    frame = pd.DataFrame(rows, columns=columns, dtype=object)[expected]
    frame["source_row"] = pd.Series(sources, dtype="int64")
    if frame.empty:
        warnings.append("file has a header but no data rows")

    result = ExtractResult(table, path, frame, malformed, warnings, list(header), blank_lines)
    log.info("%s: read %d rows from %s (%d malformed, %d blank lines skipped); columns %s -> %s",
             table, len(frame), path.name, len(malformed), blank_lines, header, expected)
    for message in warnings:
        log.warning("%s: %s", table, message)
    if malformed:
        log.warning("%s: %d malformed row(s) will be rejected", table, len(malformed))
    return result


def extract_all(raw_dir: Path | str) -> dict[str, ExtractResult]:
    """Read all four raw files. Raises ExtractionError if any of them is unusable."""
    raw_dir = Path(raw_dir)
    results: dict[str, ExtractResult] = {}
    for table, filename in RAW_FILES.items():
        results[table] = read_csv_file(raw_dir / filename, table)
    return results
