"""Pipeline orchestration and command line entry point.

    python -m src.pipeline --dry-run          # extract, transform, write files, report
    python -m src.pipeline --init-db          # also create the database/tables if missing, then load
    python -m src.pipeline                    # extract, transform, load into MySQL
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from sqlalchemy.engine import Engine

from src import database
from src.extract import ExtractionError, ExtractResult, extract_all
from src.load import LoadError, LoadResult, load_tables
from src.logger import get_logger, setup_logging
from src.report import build_report, write_reports
from src.transform import (
    TableResult, malformed_rows_frame, rejected_id_set, transform_customers, transform_order_details,
    transform_orders, transform_products,
)

log = get_logger("pipeline")
PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class PipelineConfig:
    raw_dir: Path = PROJECT_ROOT / "data" / "raw"
    processed_dir: Path = PROJECT_ROOT / "data" / "processed"
    rejected_dir: Path = PROJECT_ROOT / "data" / "rejected"
    reports_dir: Path = PROJECT_ROOT / "reports"
    log_dir: Path = PROJECT_ROOT / "logs"
    as_of: date | None = None          # date rules (no future dates) are applied relative to this; default today
    dry_run: bool = False
    init_db: bool = False
    env_file: Path | None = None


class _Stages:
    """Records how long each stage took."""

    def __init__(self) -> None:
        self.seconds: dict[str, float] = {}
        self.current = "start"

    @contextmanager
    def stage(self, name: str):
        self.current = name
        started = time.perf_counter()
        log.info("--- stage: %s ---", name)
        try:
            yield
        finally:
            self.seconds[name] = time.perf_counter() - started


def transform_all(extracted: dict[str, ExtractResult], as_of: date) -> dict[str, TableResult]:
    """Transform the four tables in dependency order and add malformed lines to the rejected sets."""
    customers = transform_customers(extracted["customers"].data, as_of)
    products = transform_products(extracted["products"].data)
    rejected_customers = rejected_id_set(customers.rejected, "customer_id", customers.valid)
    rejected_products = rejected_id_set(products.rejected, "product_id", products.valid)

    orders = transform_orders(extracted["orders"].data, customers.valid, rejected_customers, as_of)
    rejected_orders = rejected_id_set(orders.rejected, "order_id", orders.valid)

    details = transform_order_details(extracted["order_details"].data, orders.valid, rejected_orders,
                                      products.valid, rejected_products)
    results = {"customers": customers, "products": products, "orders": orders, "order_details": details}

    for name, result in results.items():
        malformed = extracted[name].malformed
        if malformed:
            columns = [c for c in result.rejected.columns if c not in ("source_row", "reject_reasons")]
            extra = malformed_rows_frame(malformed, columns)
            result.rejected = pd.concat([result.rejected, extra], ignore_index=True).sort_values("source_row", ignore_index=True)
            result.input_rows += len(malformed)
        assert len(result.valid) + len(result.rejected) == result.input_rows, f"{name}: counts do not reconcile"
        log.info("%s: %d input rows -> %d valid, %d rejected; corrected values: %s; warnings: %s",
                 name, result.input_rows, len(result.valid), len(result.rejected), result.fixes, result.warnings)
    return results


def write_outputs(results: dict[str, TableResult], processed_dir: Path, rejected_dir: Path) -> None:
    """Write cleaned and rejected rows as CSV. Existing files are overwritten (one snapshot per run)."""
    processed_dir.mkdir(parents=True, exist_ok=True)
    rejected_dir.mkdir(parents=True, exist_ok=True)
    for name, result in results.items():
        result.valid.to_csv(processed_dir / f"{name}_clean.csv", index=False, float_format="%.2f")
        result.rejected.to_csv(rejected_dir / f"{name}_rejected.csv", index=False)


def run_pipeline(config: PipelineConfig, engine: Engine | None = None) -> dict:
    """Run the full pipeline and return the run report (also written to config.reports_dir).

    `engine` can be passed in (tests do this); otherwise one is built from the environment.
    The report's run.status is SUCCESS or FAILED; failures are logged and reported, not raised.
    """
    started = datetime.now()
    run_id = started.strftime("%Y%m%d_%H%M%S")
    as_of = config.as_of or date.today()
    stages = _Stages()
    extracted = transformed = loaded = None
    error = None
    database_label = None
    own_engine = False

    log.info("Run %s started (dry_run=%s, as_of=%s)", run_id, config.dry_run, as_of)
    try:
        with stages.stage("extract"):
            extracted = extract_all(config.raw_dir)

        with stages.stage("transform"):
            transformed = transform_all(extracted, as_of)

        with stages.stage("write_files"):
            write_outputs(transformed, config.processed_dir, config.rejected_dir)

        if config.dry_run:
            log.info("Dry run: skipping database load")
        else:
            with stages.stage("load"):
                if engine is None:
                    settings = database.load_settings(config.env_file)
                    database_label = settings.describe()
                    if config.init_db:
                        database.init_database(settings)
                    engine = database.create_db_engine(settings)
                    own_engine = True
                    log.info("MySQL server version %s", database.check_connection(engine))
                else:
                    database_label = f"{engine.dialect.name} (supplied engine)"
                loaded = load_tables(engine, {n: r.valid for n, r in transformed.items()})
        status = "SUCCESS"
    except (ExtractionError, LoadError, database.DatabaseConfigError, database.DatabaseSetupError) as exc:
        status = "FAILED"
        error = {"stage": stages.current, "type": type(exc).__name__, "message": str(exc)}
        log.error("Run %s failed in stage '%s': %s", run_id, stages.current, exc)
    except Exception as exc:  # last-resort boundary: record the failure in the report, keep the traceback in the log
        status = "FAILED"
        error = {"stage": stages.current, "type": type(exc).__name__, "message": str(exc)}
        log.exception("Run %s failed unexpectedly in stage '%s'", run_id, stages.current)
    finally:
        if own_engine and engine is not None:
            engine.dispose()

    report = build_report(
        run_id=run_id, status=status, started_at=started, finished_at=datetime.now(), as_of=str(as_of),
        dry_run=config.dry_run, database=database_label, stage_seconds=stages.seconds,
        extracted=extracted, transformed=transformed, loaded=loaded, error=error)
    json_path, md_path = write_reports(report, config.reports_dir)
    log.info("Run %s finished with status %s; reports: %s, %s", run_id, status, json_path.name, md_path.name)
    return report


def parse_args(argv: list[str] | None = None) -> PipelineConfig:
    p = argparse.ArgumentParser(description="Retail sales ETL: CSV -> clean/validate -> MySQL")
    p.add_argument("--raw-dir", type=Path, default=PipelineConfig.raw_dir)
    p.add_argument("--processed-dir", type=Path, default=PipelineConfig.processed_dir)
    p.add_argument("--rejected-dir", type=Path, default=PipelineConfig.rejected_dir)
    p.add_argument("--reports-dir", type=Path, default=PipelineConfig.reports_dir)
    p.add_argument("--log-dir", type=Path, default=PipelineConfig.log_dir)
    p.add_argument("--as-of", type=date.fromisoformat, default=None, metavar="YYYY-MM-DD",
                   help="treat this as 'today' for the no-future-dates rule (default: today)")
    p.add_argument("--dry-run", action="store_true", help="skip the database load")
    p.add_argument("--init-db", action="store_true", help="create the database and tables if they do not exist")
    p.add_argument("--env-file", type=Path, default=None, help="path to a .env file (default: .env in the working directory)")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = p.parse_args(argv)
    config = PipelineConfig(args.raw_dir, args.processed_dir, args.rejected_dir, args.reports_dir, args.log_dir,
                            args.as_of, args.dry_run, args.init_db, args.env_file)
    setup_logging(config.log_dir, getattr(logging, args.log_level))
    return config


def main(argv: list[str] | None = None) -> int:
    config = parse_args(argv)
    report = run_pipeline(config)
    return 0 if report["run"]["status"] == "SUCCESS" else 1


if __name__ == "__main__":
    sys.exit(main())
