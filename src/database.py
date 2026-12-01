"""Database connection settings, table definitions and schema creation.

Credentials are read from environment variables (optionally via a .env file)
and are never written to the logs.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import (
    Column, Date, ForeignKey, Integer, MetaData, Numeric, String, Table,
    UniqueConstraint, create_engine, text,
)
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import SQLAlchemyError

from src.logger import get_logger

log = get_logger("database")

SCHEMA_FILE = Path(__file__).resolve().parent.parent / "config" / "schema.sql"


class DatabaseConfigError(Exception):
    """Raised when required connection settings are missing."""


class DatabaseSetupError(Exception):
    """Raised when the server cannot be reached or the database/schema cannot be created."""


@dataclass(frozen=True)
class DatabaseSettings:
    host: str
    port: int
    user: str
    password: str
    name: str

    def url(self, include_database: bool = True) -> URL:
        return URL.create(
            "mysql+pymysql",
            username=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            database=self.name if include_database else None,
            query={"charset": "utf8mb4"},
        )

    def describe(self) -> str:
        """Connection summary that is safe to log (no password)."""
        return f"{self.user}@{self.host}:{self.port}/{self.name}"


def load_settings(env_file: str | Path | None = None) -> DatabaseSettings:
    """Read DB_HOST, DB_PORT, DB_USER, DB_PASSWORD and DB_NAME from the environment."""
    if env_file:
        load_dotenv(env_file, override=False)
    else:
        load_dotenv(override=False)

    missing = [k for k in ("DB_USER", "DB_PASSWORD", "DB_NAME") if not os.getenv(k)]
    if missing:
        raise DatabaseConfigError(
            f"Missing environment variable(s): {', '.join(missing)}. Copy .env.example to .env and fill it in."
        )
    try:
        port = int(os.getenv("DB_PORT", "3306"))
    except ValueError as exc:
        raise DatabaseConfigError("DB_PORT must be an integer") from exc
    return DatabaseSettings(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=port,
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        name=os.environ["DB_NAME"],
    )


def create_db_engine(settings: DatabaseSettings) -> Engine:
    return create_engine(settings.url(), pool_pre_ping=True, future=True)


def check_connection(engine: Engine) -> str:
    """Run a trivial query and return the server version string."""
    try:
        with engine.connect() as conn:
            return str(conn.execute(text("SELECT VERSION()")).scalar())
    except SQLAlchemyError as exc:
        raise DatabaseSetupError(f"could not connect to {engine.url.render_as_string(hide_password=True)}: "
                                 f"{getattr(exc, 'orig', exc)}") from exc


def _split_statements(sql_text: str) -> list[str]:
    lines = [ln for ln in sql_text.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def init_database(settings: DatabaseSettings, schema_file: Path = SCHEMA_FILE) -> None:
    """Create the database (if missing) and the four tables (if missing).

    Needs a user with CREATE privileges. Existing tables and data are untouched.
    """
    if not settings.name.replace("_", "").isalnum():
        raise DatabaseConfigError("DB_NAME may only contain letters, digits and underscores")
    server_engine = create_engine(settings.url(include_database=False), future=True)
    engine = None
    try:
        with server_engine.begin() as conn:
            conn.exec_driver_sql(
                f"CREATE DATABASE IF NOT EXISTS `{settings.name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
        engine = create_db_engine(settings)
        with engine.begin() as conn:
            for statement in _split_statements(schema_file.read_text(encoding="utf-8")):
                # '%' must be doubled because the driver treats it as a parameter marker
                conn.exec_driver_sql(statement.replace("%", "%%"))
        log.info("Database '%s' and its tables are in place", settings.name)
    except SQLAlchemyError as exc:
        raise DatabaseSetupError(f"could not create database/schema on {settings.describe()}: "
                                 f"{getattr(exc, 'orig', exc)}") from exc
    finally:
        server_engine.dispose()
        if engine is not None:
            engine.dispose()


# ---------------------------------------------------------------------------
# Table definitions used by the loader. They mirror config/schema.sql (keys and
# types only; the CHECK constraints live in the MySQL schema). They also let the
# tests build the same tables in SQLite.
# ---------------------------------------------------------------------------
metadata = MetaData()

customers = Table(
    "customers", metadata,
    Column("customer_id", Integer, primary_key=True, autoincrement=False),
    Column("first_name", String(50), nullable=False),
    Column("last_name", String(50), nullable=False),
    Column("email", String(120), nullable=False),
    Column("city", String(60), nullable=False),
    Column("registration_date", Date, nullable=False),
    UniqueConstraint("email", name="uq_customers_email"),
)

products = Table(
    "products", metadata,
    Column("product_id", Integer, primary_key=True, autoincrement=False),
    Column("product_name", String(100), nullable=False),
    Column("category", String(50), nullable=False),
    Column("price", Numeric(10, 2), nullable=False),
    Column("stock_quantity", Integer, nullable=False, default=0),
    UniqueConstraint("product_name", name="uq_products_product_name"),
)

orders = Table(
    "orders", metadata,
    Column("order_id", Integer, primary_key=True, autoincrement=False),
    Column("customer_id", Integer, ForeignKey("customers.customer_id"), nullable=False),
    Column("order_date", Date, nullable=False),
    Column("order_status", String(20), nullable=False),
)

order_details = Table(
    "order_details", metadata,
    Column("order_detail_id", Integer, primary_key=True, autoincrement=False),
    Column("order_id", Integer, ForeignKey("orders.order_id"), nullable=False),
    Column("product_id", Integer, ForeignKey("products.product_id"), nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("unit_price", Numeric(10, 2), nullable=False),
    UniqueConstraint("order_id", "product_id", name="uq_order_details_order_product"),
)

# Dependency order: parents before children.
LOAD_ORDER = ["customers", "products", "orders", "order_details"]
TABLES = {t.name: t for t in (customers, products, orders, order_details)}
PRIMARY_KEYS = {"customers": "customer_id", "products": "product_id",
                "orders": "order_id", "order_details": "order_detail_id"}
