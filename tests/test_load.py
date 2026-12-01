import os
from datetime import date
from decimal import Decimal
from unittest import mock

import pandas as pd
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from src import database
from src.load import LoadError, load_tables, to_records


def frames(**overrides):
    data = {
        "customers": pd.DataFrame({"customer_id": [1, 2], "first_name": ["Nimal", "Ayesha"], "last_name": ["Perera", "Silva"],
                                   "email": ["n@example.com", "a@example.com"], "city": ["Colombo", "Kandy"],
                                   "registration_date": [date(2025, 1, 1), date(2025, 2, 1)]}),
        "products": pd.DataFrame({"product_id": [1, 2], "product_name": ["Mouse", "Cable"], "category": ["Electronics"] * 2,
                                  "price": [3490.0, 1290.0], "stock_quantity": [10, 20]}),
        "orders": pd.DataFrame({"order_id": [10, 11], "customer_id": [1, 2], "order_date": [date(2025, 3, 1), date(2025, 3, 2)],
                                "order_status": ["Completed", "Pending"]}),
        "order_details": pd.DataFrame({"order_detail_id": [100, 101, 102], "order_id": [10, 10, 11], "product_id": [1, 2, 1],
                                       "quantity": [1, 2, 1], "unit_price": [3490.0, 1290.0, 3490.0]}),
    }
    data.update(overrides)
    return data


def count(engine, table):
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(database.TABLES[table])).scalar_one()


def test_to_records_uses_plain_python_types():
    record = to_records(frames()["products"], "products")[0]
    assert record == {"product_id": 1, "product_name": "Mouse", "category": "Electronics",
                      "price": Decimal("3490.00"), "stock_quantity": 10}
    assert isinstance(record["product_id"], int)
    assert isinstance(to_records(frames()["customers"], "customers")[0]["registration_date"], date)


def test_load_inserts_all_tables_in_dependency_order(sqlite_engine):
    result = load_tables(sqlite_engine, frames())
    assert [count(sqlite_engine, t) for t in database.LOAD_ORDER] == [2, 2, 2, 3]
    assert {n: s.inserted for n, s in result.tables.items()} == {"customers": 2, "products": 2, "orders": 2, "order_details": 3}


def test_running_twice_does_not_duplicate_rows(sqlite_engine):
    load_tables(sqlite_engine, frames())
    second = load_tables(sqlite_engine, frames())
    assert [count(sqlite_engine, t) for t in database.LOAD_ORDER] == [2, 2, 2, 3]
    assert all(s.inserted == 0 and s.already_present == s.attempted for s in second.tables.values())


def test_changed_record_is_updated_not_duplicated(sqlite_engine):
    load_tables(sqlite_engine, frames())
    changed = frames()
    changed["orders"] = changed["orders"].assign(order_status=["Returned", "Pending"])
    load_tables(sqlite_engine, changed)
    with sqlite_engine.connect() as conn:
        assert conn.execute(text("SELECT order_status FROM orders WHERE order_id = 10")).scalar() == "Returned"
    assert count(sqlite_engine, "orders") == 2


def test_empty_frames_are_fine(sqlite_engine):
    empty = {k: v.iloc[0:0] for k, v in frames().items()}
    assert all(s.attempted == 0 for s in load_tables(sqlite_engine, empty).tables.values())


def test_foreign_key_violation_rolls_back_everything(sqlite_engine):
    bad = frames()
    bad["orders"] = bad["orders"].assign(customer_id=[1, 999])        # customer 999 does not exist
    with pytest.raises(LoadError) as error:
        load_tables(sqlite_engine, bad)
    assert error.value.table == "orders"
    assert [count(sqlite_engine, t) for t in database.LOAD_ORDER] == [0, 0, 0, 0]   # customers/products were rolled back too


def test_unique_violation_rolls_back(sqlite_engine):
    load_tables(sqlite_engine, frames())
    clash = frames()
    clash["customers"] = pd.DataFrame({"customer_id": [3], "first_name": ["X"], "last_name": ["Y"], "email": ["n@example.com"],
                                       "city": ["Galle"], "registration_date": [date(2025, 5, 1)]})   # email already used by customer 1
    with pytest.raises(LoadError):
        load_tables(sqlite_engine, clash)
    assert count(sqlite_engine, "customers") == 2


def test_database_outage_is_reported_as_load_error():
    engine = mock.MagicMock()
    engine.begin.side_effect = OperationalError("connect", {}, Exception("Can't connect to MySQL server"))
    with pytest.raises(LoadError, match="Can't connect"):
        load_tables(engine, frames())


def test_missing_column_in_frame_is_reported(sqlite_engine):
    bad = frames()
    bad["products"] = bad["products"].drop(columns="price")
    with pytest.raises(LoadError, match="missing column"):
        load_tables(sqlite_engine, bad)


def test_unsupported_dialect(sqlite_engine):
    with mock.patch.object(sqlite_engine.dialect, "name", "oracle"):
        with pytest.raises(LoadError, match="Unsupported"):
            load_tables(sqlite_engine, frames())


# ------------------------------------------------------------- settings handling
def test_settings_require_credentials(no_db_env, tmp_path):
    with pytest.raises(database.DatabaseConfigError, match="DB_USER"):
        database.load_settings(tmp_path / "missing.env")


def test_settings_read_env_file_and_hide_password(no_db_env, tmp_path):
    env = tmp_path / "x.env"
    env.write_text("DB_USER=u\nDB_PASSWORD=s3cret@:/pw\nDB_NAME=db1\nDB_PORT=3307\n")
    settings = database.load_settings(env)
    assert settings.port == 3307 and "s3cret" not in settings.describe()
    assert "s3cret" not in settings.url().render_as_string(hide_password=True)
    assert settings.url().password == "s3cret@:/pw"                    # special characters survive intact


def test_settings_reject_bad_port(no_db_env, monkeypatch, tmp_path):
    monkeypatch.setenv("DB_USER", "u"); monkeypatch.setenv("DB_PASSWORD", "p"); monkeypatch.setenv("DB_NAME", "d")
    monkeypatch.setenv("DB_PORT", "abc")
    with pytest.raises(database.DatabaseConfigError, match="DB_PORT"):
        database.load_settings(tmp_path / "none.env")


# ------------------------------------------------- real MySQL (opt-in) integration
@pytest.fixture
def mysql_engine():
    if not os.getenv("ETL_TEST_MYSQL"):
        pytest.skip("set ETL_TEST_MYSQL=1 (and DB_* in .env) to run MySQL integration tests")
    base = database.load_settings()
    settings = database.DatabaseSettings(base.host, base.port, base.user, base.password, "retail_etl_test")
    database.init_database(settings)
    engine = database.create_db_engine(settings)
    with engine.begin() as conn:
        for table in reversed(database.LOAD_ORDER):
            conn.execute(text(f"DELETE FROM {table}"))
    yield engine
    engine.dispose()
    cleanup = database.create_db_engine(base.__class__(base.host, base.port, base.user, base.password, "retail_etl_test"))
    with cleanup.begin() as conn:
        conn.execute(text("DROP DATABASE retail_etl_test"))
    cleanup.dispose()


@pytest.mark.mysql
def test_mysql_load_is_idempotent_and_values_round_trip(mysql_engine):
    load_tables(mysql_engine, frames())
    second = load_tables(mysql_engine, frames())
    assert all(s.inserted == 0 for s in second.tables.values())
    with mysql_engine.connect() as conn:
        assert conn.execute(text("SELECT price FROM products WHERE product_id = 1")).scalar() == Decimal("3490.00")
        assert conn.execute(text("SELECT registration_date FROM customers WHERE customer_id = 2")).scalar() == date(2025, 2, 1)


@pytest.mark.mysql
def test_mysql_foreign_key_failure_rolls_back_whole_load(mysql_engine):
    bad = frames()
    bad["order_details"] = bad["order_details"].assign(product_id=[1, 2, 999])
    with pytest.raises(LoadError, match="order_details"):
        load_tables(mysql_engine, bad)
    with mysql_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM customers")).scalar() == 0


@pytest.mark.mysql
def test_mysql_check_constraint_rejects_bad_price_and_rolls_back(mysql_engine):
    bad = frames()
    bad["products"] = bad["products"].assign(price=[3490.0, 0.0])
    with pytest.raises(LoadError):
        load_tables(mysql_engine, bad)
    with mysql_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM products")).scalar() == 0
