"""Run report: a JSON file for machines and a Markdown data quality report for people."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from src.extract import ExtractResult
from src.load import LoadResult
from src.transform import TableResult
from src.validate import reason_code_counts

SAMPLE_REJECTIONS_PER_TABLE = 3


def build_report(*, run_id: str, status: str, started_at: datetime, finished_at: datetime, as_of: str,
                 dry_run: bool, database: str | None, stage_seconds: dict[str, float],
                 extracted: dict[str, ExtractResult] | None = None,
                 transformed: dict[str, TableResult] | None = None,
                 loaded: LoadResult | None = None, error: dict | None = None) -> dict:
    tables: dict[str, dict] = {}
    for name, result in (transformed or {}).items():
        extract = (extracted or {}).get(name)
        rejected = result.rejected
        tables[name] = {
            "input_rows": result.input_rows,
            "valid_rows": len(result.valid),
            "rejected_rows": len(rejected),
            "rejection_rate_pct": round(100 * len(rejected) / result.input_rows, 2) if result.input_rows else 0.0,
            "malformed_lines": len(extract.malformed) if extract else 0,
            "rejections_by_rule": reason_code_counts(rejected["reject_reasons"]) if len(rejected) else {},
            "values_corrected": result.fixes,
            "warnings": result.warnings,
            "extraction_warnings": extract.warnings if extract else [],
            "sample_rejections": [
                {"source_row": int(r.source_row), "reasons": r.reject_reasons}
                for r in rejected.head(SAMPLE_REJECTIONS_PER_TABLE).itertuples()
            ],
        }
    return {
        "run": {
            "run_id": run_id,
            "status": status,
            "started_at": started_at.isoformat(timespec="seconds"),
            "finished_at": finished_at.isoformat(timespec="seconds"),
            "duration_seconds": round((finished_at - started_at).total_seconds(), 2),
            "as_of_date": as_of,
            "dry_run": dry_run,
            "database": database,
            "stage_seconds": {k: round(v, 3) for k, v in stage_seconds.items()},
            "error": error,
        },
        "tables": tables,
        "load": {name: asdict(stats) for name, stats in (loaded.tables if loaded else {}).items()},
    }


def render_markdown(report: dict) -> str:
    run = report["run"]
    lines = [
        f"# ETL run report: {run['run_id']}",
        "",
        f"- Status: **{run['status']}**",
        f"- Started: {run['started_at']}, finished: {run['finished_at']} ({run['duration_seconds']} s)",
        f"- Date rules applied as of: {run['as_of_date']}",
        f"- Mode: {'dry run (no database load)' if run['dry_run'] else 'load into ' + str(run['database'])}",
    ]
    if run["error"]:
        lines.append(f"- Error in stage `{run['error']['stage']}`: {run['error']['message']}")
    lines += ["", "## Row counts", "",
              "| Table | Input rows | Valid | Rejected | Rejection rate | Malformed lines |",
              "|---|---:|---:|---:|---:|---:|"]
    for name, t in report["tables"].items():
        lines.append(f"| {name} | {t['input_rows']} | {t['valid_rows']} | {t['rejected_rows']} | "
                     f"{t['rejection_rate_pct']}% | {t['malformed_lines']} |")

    lines += ["", "## Rejections by rule", ""]
    for name, t in report["tables"].items():
        lines.append(f"**{name}**")
        lines.append("")
        if t["rejections_by_rule"]:
            lines += ["| Rule | Count |", "|---|---:|"]
            lines += [f"| {code} | {count} |" for code, count in t["rejections_by_rule"].items()]
            lines.append("")
            lines.append("Counts are per reason, so a row that failed two rules is counted under both.")
        else:
            lines.append("No rejected rows.")
        lines.append("")

    lines += ["## Values corrected in accepted rows", "", "| Table | Correction | Count |", "|---|---|---:|"]
    for name, t in report["tables"].items():
        for key, count in t["values_corrected"].items():
            lines.append(f"| {name} | {key} | {count} |")

    warnings = [(n, k, c) for n, t in report["tables"].items() for k, c in t["warnings"].items()]
    if warnings:
        lines += ["", "## Warnings (kept, not rejected)", "", "| Table | Check | Count |", "|---|---|---:|"]
        lines += [f"| {n} | {k} | {c} |" for n, k, c in warnings]

    lines += ["", "## Example rejected records", ""]
    for name, t in report["tables"].items():
        for sample in t["sample_rejections"]:
            lines.append(f"- {name}, source row {sample['source_row']}: {sample['reasons']}")

    if report["load"]:
        lines += ["", "## Database load", "",
                  "| Table | Processed | New | Already present | Rows before | Rows after |",
                  "|---|---:|---:|---:|---:|---:|"]
        for name, s in report["load"].items():
            lines.append(f"| {name} | {s['attempted']} | {s['inserted']} | {s['already_present']} | "
                         f"{s['rows_before']} | {s['rows_after']} |")
    lines.append("")
    return "\n".join(lines)


def write_reports(report: dict, reports_dir: Path | str) -> tuple[Path, Path]:
    reports_dir = Path(reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)
    run_id = report["run"]["run_id"]
    json_path = reports_dir / f"run_{run_id}.json"
    md_path = reports_dir / f"run_{run_id}.md"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path
