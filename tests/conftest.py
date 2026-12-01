"""Shared fixtures. Each test gets its own temporary files and an in-memory SQLite database."""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool

from src import database
from src.extract import EXPECTED_COLUMNS

AS_OF = date(2026, 7, 31)


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def make_raw(table: str, rows: list[dict]) -> pd.DataFrame:
    """Build a raw-style frame (strings plus source_row) for one table."""
    columns = EXPECTED_COLUMNS[table]
    frame = pd.DataFrame([[r.get(c, "") for c in columns] for r in rows], columns=columns, dtype=object)
    frame["source_row"] = range(2, 2 + len(rows))
    return frame


@pytest.fixture
def as_of() -> date:
    return AS_OF


@pytest.fixture
def sqlite_engine():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    database.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    """The full raw dataset with injected faults, generated once per test module."""
    from generate_raw_data import generate
    out = tmp_path_factory.mktemp("raw")
    manifest = generate(out)
    return out, manifest


def pipeline_config(tmp_path: Path, raw_dir: Path, **overrides):
    from src.pipeline import PipelineConfig
    values = dict(raw_dir=raw_dir, processed_dir=tmp_path / "processed", rejected_dir=tmp_path / "rejected",
                  reports_dir=tmp_path / "reports", log_dir=tmp_path / "logs", as_of=AS_OF)
    values.update(overrides)
    return PipelineConfig(**values)


@pytest.fixture
def no_db_env(monkeypatch):
    """Start the test with no DB_* variables, and restore the real environment afterwards.

    load_dotenv() writes into os.environ, so without this a test that loads a temporary
    .env file would leak its values into later tests. Setting each key first makes
    monkeypatch remember (and undo) whatever load_dotenv adds.
    """
    for key in ("DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD", "DB_NAME"):
        monkeypatch.setenv(key, "placeholder")
        monkeypatch.delenv(key)
