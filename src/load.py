"""Loading: write validated rows to the database in dependency order, in one transaction.

Rows are written with an upsert (INSERT ... ON DUPLICATE KEY UPDATE on MySQL), keyed on
each table's primary key. Running the pipeline again on the same files therefore
inserts nothing new and leaves the data unchanged, and a corrected record
overwrites the older version of itself. If anything fails, the whole load is
rolled back, so the database never holds children without their parents.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from src.database import LOAD_ORDER, PRIMARY_KEYS, TABLES
from src.logger import get_logger

log = get_logger("load")

CHUNK_SIZE = 500


class LoadError(Exception):
    """The load failed and was rolled back."""

    def __init__(self, message: str, table: str | None = None):
        super().__init__(message)
        self.table = table


@dataclass
class TableLoadStats:
    table: str
    attempted: int = 0
    inserted: int = 0           # primary keys that were not in the table before this run
    already_present: int = 0    # primary keys that existed and were upserted
    rows_before: int = 0
    rows_after: int = 0


@dataclass
class LoadResult:
    tables: dict[str, TableLoadStats] = field(default_factory=dict)


def _to_python(value, column_type: str):
    if column_type == "price":
        return Decimal(f"{float(value):.2f}")
    if column_type == "date":
        return value if isinstance(value, date) else pd.Timestamp(value).date()
    if column_type == "int":
        return int(value)
    return str(value)


def _column_types(table_name: str) -> dict[str, str]:
    table = TABLES[table_name]
    types = {}
    for column in table.columns:
        py = column.type.python_type.__name__
        types[column.name] = {"int": "int", "date": "date", "Decimal": "price"}.get(py, "str")
    return types


def to_records(frame: pd.DataFrame, table_name: str) -> list[dict]:
    """DataFrame rows -> list of dicts with plain Python values for the table's columns."""
    types = _column_types(table_name)
    columns = [c for c in TABLES[table_name].columns.keys()]
    missing = [c for c in columns if c not in frame.columns]
    if missing:
        raise LoadError(f"{table_name}: frame is missing column(s) {missing}", table_name)
    return [{c: _to_python(row[c], types[c]) for c in columns} for row in frame[columns].to_dict("records")]


def _upsert_statement(dialect: str, table_name: str):
    table = TABLES[table_name]
    pk = PRIMARY_KEYS[table_name]
    update_columns = [c.name for c in table.columns if c.name != pk]
    if dialect == "mysql":
        from sqlalchemy.dialects.mysql import insert
        stmt = insert(table)
        return stmt.on_duplicate_key_update({c: stmt.inserted[c] for c in update_columns})
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
        stmt = insert(table)
        return stmt.on_conflict_do_update(index_elements=[pk], set_={c: stmt.excluded[c] for c in update_columns})
    raise LoadError(f"Unsupported database dialect '{dialect}'", table_name)


def _existing_ids(conn: Connection, table_name: str, ids: list[int]) -> set[int]:
    table, pk = TABLES[table_name], PRIMARY_KEYS[table_name]
    found: set[int] = set()
    for start in range(0, len(ids), CHUNK_SIZE):
        chunk = ids[start:start + CHUNK_SIZE]
        found.update(row[0] for row in conn.execute(select(table.c[pk]).where(table.c[pk].in_(chunk))))
    return found


def _count(conn: Connection, table_name: str) -> int:
    return int(conn.execute(select(func.count()).select_from(TABLES[table_name])).scalar_one())


def load_tables(engine: Engine, frames: dict[str, pd.DataFrame]) -> LoadResult:
    """Upsert all tables in one transaction (customers, products, orders, order_details)."""
    result = LoadResult()
    current = None
    try:
        with engine.begin() as conn:
            for table_name in LOAD_ORDER:
                current = table_name
                frame = frames[table_name]
                stats = TableLoadStats(table_name, attempted=len(frame), rows_before=_count(conn, table_name))
                if not frame.empty:
                    records = to_records(frame, table_name)
                    ids = [r[PRIMARY_KEYS[table_name]] for r in records]
                    existing = _existing_ids(conn, table_name, ids)
                    conn.execute(_upsert_statement(engine.dialect.name, table_name), records)
                    stats.already_present = len(existing)
                    stats.inserted = len(ids) - len(existing)
                stats.rows_after = _count(conn, table_name)
                result.tables[table_name] = stats
                log.info("%s: %d rows processed, %d new, %d already present (%d -> %d rows in table)",
                         table_name, stats.attempted, stats.inserted, stats.already_present,
                         stats.rows_before, stats.rows_after)
    except LoadError:
        log.error("Load failed; transaction rolled back")
        raise
    except SQLAlchemyError as exc:
        detail = getattr(exc, "orig", exc)
        log.error("Load failed in table '%s'; transaction rolled back: %s", current, detail)
        raise LoadError(f"load into '{current}' failed and was rolled back: {detail}", current) from exc
    return result
