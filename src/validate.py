"""Reusable validation functions.

Every function takes a DataFrame or Series and returns a Series of rejection
reasons with the same index: an empty string for rows that pass, otherwise text
of the form "code: detail". Reasons from several checks are joined with
combine_reasons(), so a row failing more than one rule records all of them.
Nothing here drops rows; the caller decides what to do with the reasons.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Iterable

import pandas as pd

EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")
REASON_SEPARATOR = " | "


def _blank(index: pd.Index) -> pd.Series:
    return pd.Series("", index=index, dtype=object)


def _flag(mask: pd.Series, message) -> pd.Series:
    """Reason text where mask is True, empty string elsewhere. message may be a str or a Series."""
    mask = mask.fillna(False).astype(bool)
    if isinstance(message, pd.Series):
        return message.where(mask, "").astype(object)
    return pd.Series(message, index=mask.index, dtype=object).where(mask, "")


def combine_reasons(*reason_series: pd.Series) -> pd.Series:
    """Join the non-empty reasons of several checks, row by row."""
    if not reason_series:
        raise ValueError("combine_reasons needs at least one Series")
    index = reason_series[0].index
    joined = [REASON_SEPARATOR.join(part for part in parts if part) for parts in zip(*reason_series)]
    return pd.Series(joined, index=index, dtype=object)


def _fmt(number: float) -> str:
    """Plain number text: 5000000 not 5e+06, 12.5 not 12.50."""
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _text(series: pd.Series) -> pd.Series:
    return series.fillna("").astype(str).str.strip()


# ---------------------------------------------------------------- field checks
def required(df: pd.DataFrame, columns: Iterable[str]) -> pd.Series:
    """Fail where a required column is null or blank."""
    out = _blank(df.index)
    for column in columns:
        out = combine_reasons(out, _flag(_text(df[column]) == "", f"missing_value: {column} is required"))
    return out


def invalid_conversion(raw: pd.Series, converted: pd.Series, column: str, kind: str) -> pd.Series:
    """Fail where a non-blank raw value could not be converted (kind: integer, number, date...)."""
    raw_text = _text(raw)
    mask = (raw_text != "") & converted.isna()
    return _flag(mask, raw_text.map(lambda v: f"invalid_{kind}: {column}={v!r}"))


def valid_email(series: pd.Series, column: str = "email") -> pd.Series:
    text = _text(series)
    matches = text.map(lambda v: bool(EMAIL_PATTERN.match(v))).astype(bool)
    bad = (text != "") & ~matches
    return _flag(bad, text.map(lambda v: f"invalid_email: {column}={v!r}"))


def max_length(series: pd.Series, limit: int, column: str) -> pd.Series:
    return _flag(_text(series).str.len() > limit, f"value_too_long: {column} is longer than {limit} characters")


def in_range(numbers: pd.Series, low: float, high: float, column: str) -> pd.Series:
    """Fail where a (already converted) number is outside [low, high]. NaN is ignored."""
    bad = numbers.notna() & ((numbers < low) | (numbers > high))
    return _flag(bad, numbers.map(lambda v: f"out_of_range: {column}={_fmt(v)} (allowed {_fmt(low)} to {_fmt(high)})"))


def date_in_range(dates: pd.Series, earliest: date, latest: date, column: str) -> pd.Series:
    """Fail where a parsed date is before `earliest` or after `latest`. NaT is ignored."""
    early = dates < pd.Timestamp(earliest)
    late = dates > pd.Timestamp(latest)
    shown = dates.dt.strftime("%Y-%m-%d")
    return combine_reasons(
        _flag(early, shown.map(lambda v: f"out_of_range: {column} {v} is before {earliest}")),
        _flag(late, shown.map(lambda v: f"future_date: {column} {v} is after {latest}")),
    )


def not_before(dates: pd.Series, reference: pd.Series, column: str, reference_label: str) -> pd.Series:
    """Business rule: `dates` must not be earlier than the reference dates. NaT on either side is ignored."""
    bad = dates < reference
    return _flag(bad, dates.dt.strftime("%Y-%m-%d").combine(
        reference.dt.strftime("%Y-%m-%d"),
        lambda d, r: f"business_rule: {column} {d} is before {reference_label} {r}"))


def not_above(values: pd.Series, reference: pd.Series, column: str, reference_label: str) -> pd.Series:
    """Business rule: `values` must not exceed the reference values. NaN on either side is ignored."""
    bad = values > reference
    return _flag(bad, values.combine(
        reference, lambda a, b: f"business_rule: {column} {_fmt(a)} is above {reference_label} {_fmt(b)}"))


def allowed_values(series: pd.Series, allowed: Iterable[str], column: str) -> pd.Series:
    allowed_set = set(allowed)
    text = _text(series)
    bad = (text != "") & ~text.isin(allowed_set)
    return _flag(bad, text.map(lambda v: f"invalid_value: {column}={v!r} is not an allowed value"))


# ------------------------------------------------------------------ uniqueness
def find_duplicates(df: pd.DataFrame, key_columns: list[str], code: str, label: str,
                    compare_columns: list[str] | None = None) -> pd.Series:
    """Keep the first row for each key and flag the later ones.

    Needs a `source_row` column. If compare_columns is given and a later row is
    identical to the kept row on all of them, the reason is `duplicate_exact`;
    otherwise it is `code` (the same key with different content).
    """
    out = _blank(df.index)
    if df.empty:
        return out
    first_seen: dict[tuple, object] = {}
    for idx, key in zip(df.index, df[key_columns].itertuples(index=False, name=None)):
        if key not in first_seen:
            first_seen[key] = idx
            continue
        kept = first_seen[key]
        kept_row = int(df.at[kept, "source_row"])
        identical = compare_columns is not None and all(
            df.at[idx, c] == df.at[kept, c] for c in compare_columns
        )
        if identical:
            out.at[idx] = f"duplicate_exact: identical to source row {kept_row}"
        else:
            shown = key[0] if len(key) == 1 else key
            out.at[idx] = f"{code}: {label} {shown!r} already used by source row {kept_row}"
    return out


# ---------------------------------------------------------------- foreign keys
def foreign_key(ids: pd.Series, valid_ids: set, rejected_ids: set, column: str, parent: str) -> pd.Series:
    """Fail where `ids` (converted numbers, NaN = missing) has no matching valid parent.

    Distinguishes a parent that never existed in the source from one that exists
    but was itself rejected, because the fix for each is different.
    """
    present = ids.notna()
    as_int = ids.map(lambda v: int(v) if pd.notna(v) else None)
    in_valid = as_int.map(lambda v: v in valid_ids)
    in_rejected = as_int.map(lambda v: v in rejected_ids)
    missing_parent = present & ~in_valid & ~in_rejected
    rejected_parent = present & ~in_valid & in_rejected
    return combine_reasons(
        _flag(missing_parent, as_int.map(lambda v: f"fk_missing_parent: {column}={v} not found in source {parent}")),
        _flag(rejected_parent, as_int.map(lambda v: f"fk_rejected_parent: {column}={v} belongs to a rejected {parent} record")),
    )


# --------------------------------------------------------------------- helpers
def reason_codes(reasons: pd.Series) -> pd.Series:
    """Flatten reasons to a Series of rule codes, one entry per individual reason."""
    codes = []
    for text in reasons:
        for part in text.split(REASON_SEPARATOR):
            if part:
                codes.append(part.split(":", 1)[0])
    return pd.Series(codes, dtype=object)


def reason_code_counts(reasons: pd.Series) -> dict[str, int]:
    codes = reason_codes(reasons)
    return {} if codes.empty else {k: int(v) for k, v in codes.value_counts().items()}
