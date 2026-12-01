import json
from unittest import mock

import pandas as pd
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from conftest import AS_OF, pipeline_config, write_csv
from manifest_check import verify
from src import database
from src.pipeline import main, run_pipeline


@pytest.fixture(scope="module")
def dry_run(generated, tmp_path_factory):
    """One dry run over the generated dataset, shared by the read-only checks below."""
    raw_dir, manifest = generated
    out = tmp_path_factory.mktemp("dry")
    config = pipeline_config(out, raw_dir, dry_run=True)
    return run_pipeline(config), config, manifest


def test_every_injected_fault_is_handled_as_expected(dry_run):
    report, config, manifest = dry_run
    problems = verify(manifest, config.processed_dir, config.rejected_dir)
    assert problems == [], "\n".join(problems[:20])
    assert len(manifest["faults"]) > 150          # guards against the check passing on an empty manifest


def test_verification_helper_notices_a_missing_rejection(dry_run, tmp_path):
    _, config, manifest = dry_run
    victim = next(f for f in manifest["faults"] if f["table"] == "customers" and f["expect"] == "reject" and f["code"] != "malformed_row")
    rejected_dir = tmp_path / "rejected"
    rejected_dir.mkdir()
    for table in ("customers", "products", "orders", "order_details"):
        frame = pd.read_csv(config.rejected_dir / f"{table}_rejected.csv", dtype=str, keep_default_na=False)
        if table == "customers":
            frame = frame[frame["source_row"].astype(int) != victim["source_row"]]
        frame.to_csv(rejected_dir / f"{table}_rejected.csv", index=False)
    assert any("not rejected" in p for p in verify(manifest, config.processed_dir, rejected_dir))


def test_report_counts_reconcile_and_every_rejection_has_a_reason(dry_run):
    report, config, _ = dry_run
    assert report["run"]["status"] == "SUCCESS" and report["run"]["dry_run"] is True
    for table, info in report["tables"].items():
        assert info["valid_rows"] + info["rejected_rows"] == info["input_rows"]
        rejected = pd.read_csv(config.rejected_dir / f"{table}_rejected.csv", dtype=str, keep_default_na=False)
        assert len(rejected) == info["rejected_rows"]
        assert (rejected["reject_reasons"].str.strip() != "").all()
        assert len(pd.read_csv(config.processed_dir / f"{table}_clean.csv")) == info["valid_rows"]


def test_processed_data_obeys_the_business_rules(dry_run):
    _, config, _ = dry_run
    read = lambda t: pd.read_csv(config.processed_dir / f"{t}_clean.csv")
    customers, products, orders, lines = read("customers"), read("products"), read("orders"), read("order_details")
    assert customers["customer_id"].is_unique and customers["email"].is_unique and products["product_name"].str.casefold().is_unique
    assert orders["customer_id"].isin(customers["customer_id"]).all()
    assert lines["order_id"].isin(orders["order_id"]).all() and lines["product_id"].isin(products["product_id"]).all()
    assert (lines["quantity"] > 0).all() and (lines["unit_price"] > 0).all() and (products["price"] > 0).all()
    assert not lines.duplicated(["order_id", "product_id"]).any()
    merged = lines.merge(products[["product_id", "price"]], on="product_id")
    assert (merged["unit_price"] <= merged["price"] + 1e-9).all()
    merged = orders.merge(customers[["customer_id", "registration_date"]], on="customer_id")
    assert (pd.to_datetime(merged["order_date"]) >= pd.to_datetime(merged["registration_date"])).all()
    assert set(orders["order_status"]) <= {"Pending", "Shipped", "Completed", "Cancelled", "Returned"}


def test_report_files_are_written(dry_run):
    report, config, _ = dry_run
    run_id = report["run"]["run_id"]
    data = json.loads((config.reports_dir / f"run_{run_id}.json").read_text())
    assert data["tables"]["customers"]["rejections_by_rule"]["invalid_email"] >= 6
    markdown = (config.reports_dir / f"run_{run_id}.md").read_text()
    assert "## Rejections by rule" in markdown and "dry run" in markdown
    assert set(report["run"]["stage_seconds"]) == {"extract", "transform", "write_files"}


def test_pipeline_output_is_deterministic(generated, tmp_path):
    raw_dir, _ = generated
    first, second = pipeline_config(tmp_path / "a", raw_dir, dry_run=True), pipeline_config(tmp_path / "b", raw_dir, dry_run=True)
    run_pipeline(first); run_pipeline(second)
    for table in ("customers", "products", "orders", "order_details"):
        assert (first.processed_dir / f"{table}_clean.csv").read_bytes() == (second.processed_dir / f"{table}_clean.csv").read_bytes()
        assert (first.rejected_dir / f"{table}_rejected.csv").read_bytes() == (second.rejected_dir / f"{table}_rejected.csv").read_bytes()


# --------------------------------------------------------------- with a database
def table_count(engine, name):
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(database.TABLES[name])).scalar_one()


def test_load_then_rerun_is_safe(generated, tmp_path, sqlite_engine):
    raw_dir, _ = generated
    first = run_pipeline(pipeline_config(tmp_path, raw_dir), engine=sqlite_engine)
    assert first["run"]["status"] == "SUCCESS"
    for name, info in first["tables"].items():
        assert table_count(sqlite_engine, name) == info["valid_rows"] == first["load"][name]["inserted"]
    second = run_pipeline(pipeline_config(tmp_path, raw_dir), engine=sqlite_engine)
    assert second["run"]["status"] == "SUCCESS"
    assert all(s["inserted"] == 0 and s["already_present"] == s["attempted"] for s in second["load"].values())
    for name, info in second["tables"].items():
        assert table_count(sqlite_engine, name) == info["valid_rows"]


# ---------------------------------------------------------------------- failures
def test_missing_input_file_fails_cleanly_and_touches_nothing(generated, tmp_path, sqlite_engine):
    raw_dir, _ = generated
    broken = tmp_path / "raw"
    broken.mkdir()
    for f in raw_dir.glob("*_raw.csv"):
        if f.name != "order_details_raw.csv":
            (broken / f.name).write_bytes(f.read_bytes())
    config = pipeline_config(tmp_path, broken)
    report = run_pipeline(config, engine=sqlite_engine)
    assert report["run"]["status"] == "FAILED" and report["run"]["error"]["stage"] == "extract"
    assert "order_details" in report["run"]["error"]["message"]
    assert (config.reports_dir / f"run_{report['run']['run_id']}.json").exists()      # the failure is still reported
    assert all(table_count(sqlite_engine, t) == 0 for t in database.LOAD_ORDER)


def test_database_failure_is_reported_as_failed_load(generated, tmp_path):
    raw_dir, _ = generated
    engine = mock.MagicMock()
    engine.dialect.name = "mysql"
    engine.begin.side_effect = OperationalError("connect", {}, Exception("Lost connection to MySQL server"))
    report = run_pipeline(pipeline_config(tmp_path, raw_dir), engine=engine)
    assert report["run"]["status"] == "FAILED" and report["run"]["error"]["stage"] == "load"
    assert "Lost connection" in report["run"]["error"]["message"]
    assert (tmp_path / "rejected" / "customers_rejected.csv").exists()     # transform output is kept for inspection


def test_missing_database_settings_fail_with_clear_message(generated, tmp_path, no_db_env):
    raw_dir, _ = generated
    report = run_pipeline(pipeline_config(tmp_path, raw_dir, env_file=tmp_path / "none.env"))
    assert report["run"]["status"] == "FAILED" and "DB_USER" in report["run"]["error"]["message"]


def test_malformed_input_file_with_only_header_gives_empty_but_successful_run(generated, tmp_path):
    raw_dir, _ = generated
    for f in raw_dir.glob("*_raw.csv"):
        (tmp_path / "raw").mkdir(exist_ok=True)
        (tmp_path / "raw" / f.name).write_bytes(f.read_bytes())
    header = (tmp_path / "raw" / "orders_raw.csv").read_text().splitlines()[0]
    (tmp_path / "raw" / "orders_raw.csv").write_text(header + "\n")
    report = run_pipeline(pipeline_config(tmp_path, tmp_path / "raw", dry_run=True))
    assert report["run"]["status"] == "SUCCESS"
    assert report["tables"]["orders"]["input_rows"] == 0
    assert report["tables"]["order_details"]["valid_rows"] == 0          # every line now points at a missing order


def test_cli_exit_codes(generated, tmp_path, capsys):
    raw_dir, _ = generated
    args = ["--raw-dir", str(raw_dir), "--processed-dir", str(tmp_path / "p"), "--rejected-dir", str(tmp_path / "r"),
            "--reports-dir", str(tmp_path / "rep"), "--log-dir", str(tmp_path / "l"), "--as-of", AS_OF.isoformat()]
    assert main(args + ["--dry-run"]) == 0
    assert main(["--raw-dir", str(tmp_path / "nothing")] + args[2:] + ["--dry-run"]) == 1
    assert (tmp_path / "l" / "etl.log").exists()
