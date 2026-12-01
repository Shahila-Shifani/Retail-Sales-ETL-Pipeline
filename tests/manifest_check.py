"""Compare pipeline output with the fault manifest written by scripts/generate_raw_data.py."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

KEYS = ("customers", "products", "orders", "order_details")


def verify(manifest: dict, processed_dir: Path, rejected_dir: Path) -> list[str]:
    """Return a list of problems (empty means every injected fault was handled as expected)."""
    problems: list[str] = []
    for table in KEYS:
        valid = pd.read_csv(processed_dir / f"{table}_clean.csv", dtype=str)
        rejected = pd.read_csv(rejected_dir / f"{table}_rejected.csv", dtype=str, keep_default_na=False)
        rejected_by_line = dict(zip(rejected["source_row"].astype(int), rejected["reject_reasons"]))
        valid_by_line = {int(r.source_row): r for r in valid.itertuples()}
        tagged_lines = set()
        for fault in (f for f in manifest["faults"] if f["table"] == table):
            line = fault["source_row"]
            tagged_lines.add(line)
            label = f"{table} line {line} ({fault['fault']})"
            if fault["expect"] == "reject":
                if line not in rejected_by_line:
                    problems.append(f"{label}: expected rejection but row was not rejected")
                elif fault["code"] not in rejected_by_line[line]:
                    problems.append(f"{label}: expected reason '{fault['code']}', got '{rejected_by_line[line]}'")
            else:
                if line not in valid_by_line:
                    problems.append(f"{label}: should have been cleaned and kept but was rejected: {rejected_by_line.get(line)}")
                    continue
                for column, expected in fault["expected"].items():
                    actual = getattr(valid_by_line[line], column)
                    same = float(actual) == float(expected) if column in ("price", "unit_price") else actual == expected
                    if not same:
                        problems.append(f"{label}: {column} expected {expected!r}, got {actual!r}")
        for line in sorted(set(rejected_by_line) - tagged_lines):
            problems.append(f"{table} line {line}: rejected without an injected fault: {rejected_by_line[line]}")
    return problems
