import pandas as pd
import pytest

from src import validate as v


def s(*values):
    return pd.Series(list(values), dtype=object)


def test_required_flags_blank_and_null():
    df = pd.DataFrame({"a": ["x", "", "  ", None], "b": ["1", "2", "3", "4"]})
    reasons = v.required(df, ["a", "b"])
    assert reasons.tolist() == ["", "missing_value: a is required", "missing_value: a is required", "missing_value: a is required"]


def test_required_reports_every_missing_column():
    df = pd.DataFrame({"a": [""], "b": [""]})
    assert v.required(df, ["a", "b"]).iloc[0] == "missing_value: a is required | missing_value: b is required"


@pytest.mark.parametrize("email, ok", [
    ("a.b@example.com", True), ("first+tag@sub.example.co.lk", True), ("john.doe@", False),
    ("johndoe.example.com", False), ("john@@example.com", False), ("john doe@example.com", False),
    ("@example.com", False), ("john@example", False), ("john@example.c", False),
])
def test_valid_email(email, ok):
    assert (v.valid_email(s(email)).iloc[0] == "") is ok


def test_valid_email_ignores_blank_values():
    assert v.valid_email(s("")).iloc[0] == ""      # blank is the job of required()


def test_in_range_reports_outside_values_only():
    out = v.in_range(pd.Series([-1.0, 0.0, 5.0, 1001.0, float("nan")]), 0, 1000, "qty")
    assert out.tolist()[0].startswith("out_of_range: qty=-1")
    assert out.tolist()[1:3] == ["", ""]
    assert "allowed 0 to 1000" in out.iloc[3]
    assert out.iloc[4] == ""


def test_date_in_range_distinguishes_old_and_future():
    from datetime import date
    dates = pd.to_datetime(pd.Series(["2010-01-01", "2025-06-01", "2031-01-01", None]))
    out = v.date_in_range(dates, date(2015, 1, 1), date(2026, 7, 31), "d")
    assert out.iloc[0].startswith("out_of_range")
    assert out.iloc[1] == ""
    assert out.iloc[2].startswith("future_date")
    assert out.iloc[3] == ""


def test_allowed_values():
    out = v.allowed_values(s("Completed", "Delivered", ""), ["Completed", "Pending"], "order_status")
    assert out.tolist() == ["", "invalid_value: order_status='Delivered' is not an allowed value", ""]


def test_invalid_conversion_only_flags_non_blank_failures():
    raw = s("12", "abc", "")
    converted = pd.Series([12.0, float("nan"), float("nan")])
    assert v.invalid_conversion(raw, converted, "qty", "integer").tolist() == ["", "invalid_integer: qty='abc'", ""]


def test_max_length():
    assert v.max_length(s("abc", "abcdef"), 5, "name").tolist() == ["", "value_too_long: name is longer than 5 characters"]


def test_find_duplicates_keeps_first_and_labels_exact_copies():
    df = pd.DataFrame({"source_row": [2, 3, 4, 5], "id": [1, 1, 1, 2], "v": ["a", "a", "b", "c"]})
    out = v.find_duplicates(df, ["id"], "duplicate_key", "id", compare_columns=["v"])
    assert out.iloc[0] == ""                                         # first occurrence is kept
    assert out.iloc[1] == "duplicate_exact: identical to source row 2"
    assert out.iloc[2].startswith("duplicate_key: id 1 already used by source row 2")
    assert out.iloc[3] == ""


def test_find_duplicates_on_composite_key():
    df = pd.DataFrame({"source_row": [2, 3, 4], "o": [1, 1, 2], "p": [5, 5, 5]})
    out = v.find_duplicates(df, ["o", "p"], "duplicate_order_product", "(order_id, product_id)")
    assert out.tolist()[0] == "" and out.tolist()[2] == ""
    assert out.iloc[1].startswith("duplicate_order_product")


def test_find_duplicates_on_empty_frame():
    assert v.find_duplicates(pd.DataFrame({"source_row": [], "id": []}), ["id"], "x", "id").empty


def test_foreign_key_separates_missing_from_rejected_parents():
    ids = pd.Series([1.0, 2.0, 3.0, float("nan")])
    out = v.foreign_key(ids, valid_ids={1}, rejected_ids={2}, column="customer_id", parent="customer")
    assert out.iloc[0] == ""
    assert out.iloc[1].startswith("fk_rejected_parent")
    assert out.iloc[2].startswith("fk_missing_parent")
    assert out.iloc[3] == ""                                         # missing value is reported by required()


def test_not_before_and_not_above():
    d = pd.to_datetime(pd.Series(["2025-01-01", "2025-03-01"]))
    ref = pd.to_datetime(pd.Series(["2025-02-01", "2025-02-01"]))
    out = v.not_before(d, ref, "order_date", "registration_date")
    assert out.iloc[0].startswith("business_rule: order_date 2025-01-01 is before registration_date 2025-02-01")
    assert out.iloc[1] == ""
    above = v.not_above(pd.Series([100.0, 150.0, float("nan")]), pd.Series([100.0, 100.0, 100.0]), "unit_price", "list price")
    assert above.tolist() == ["", "business_rule: unit_price 150 is above list price 100", ""]


def test_combine_reasons_joins_only_non_empty():
    out = v.combine_reasons(s("a", "", ""), s("b", "c", ""))
    assert out.tolist() == ["a | b", "c", ""]


def test_reason_code_counts_counts_each_reason():
    reasons = s("invalid_email: x | missing_value: city is required", "invalid_email: y", "")
    assert v.reason_code_counts(reasons) == {"invalid_email": 2, "missing_value": 1}
    assert v.reason_code_counts(s("", "")) == {}
