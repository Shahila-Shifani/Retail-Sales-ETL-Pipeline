from datetime import date

import pandas as pd
import pytest

from conftest import make_raw
from src import transform as t


def cust(**kw):
    base = {"customer_id": "1", "first_name": "Nimal", "last_name": "Perera", "email": "nimal@example.com",
            "city": "Colombo", "registration_date": "2025-03-01"}
    base.update(kw)
    return base


# ------------------------------------------------------------------ parsing tools
@pytest.mark.parametrize("text, expected", [
    ("2025-03-15", "2025-03-15"), ("2025/03/15", "2025-03-15"), ("15/03/2025", "2025-03-15"),
    ("15-03-2025", "2025-03-15"), ("15.03.2025", "2025-03-15"), ("Mar 5, 2025", "2025-03-05"),
    ("March 5, 2025", "2025-03-05"), ("5 Mar 2025", "2025-03-05"),
])
def test_parse_date_accepts_known_formats(text, expected):
    assert t.parse_date(pd.Series([text])).dt.strftime("%Y-%m-%d").iloc[0] == expected


@pytest.mark.parametrize("text", ["2025-02-30", "31/04/2025", "2025-13-01", "not a date", "0000-00-00", "", "03/15/2025"])
def test_parse_date_rejects_impossible_or_unknown_dates(text):
    assert pd.isna(t.parse_date(pd.Series([text])).iloc[0])


@pytest.mark.parametrize("text, expected", [("3", 3.0), ("3.0", 3.0), ("-2", -2.0), ("2.5", None), ("two", None), ("", None), ("1e3", None)])
def test_parse_int(text, expected):
    result = t.parse_int(pd.Series([text])).iloc[0]
    assert (pd.isna(result)) if expected is None else result == expected


@pytest.mark.parametrize("text, expected", [
    ("1250", 1250.0), ("1,250.50", 1250.5), ("LKR 3,490.00", 3490.0), ("Rs. 1250", 1250.0), ("Rs.1250", 1250.0),
    ("-1500", -1500.0), ("free", None), ("12.345", None), ("", None), ("USD 5", None),
])
def test_parse_money(text, expected):
    result = t.parse_money(pd.Series([text])).iloc[0]
    assert (pd.isna(result)) if expected is None else result == expected


def test_clean_whitespace_collapses_and_blanks_placeholders():
    out = t.clean_whitespace(pd.Series(["  De   Zoysa ", "N/A", "null", "-", None, "ok"]))
    assert out.tolist() == ["De Zoysa", "", "", "", "", "ok"]


def test_canonical_category():
    out = t.canonical_category(pd.Series(["electronics", "HOME AND KITCHEN", "home&kitchen", "Sports & Outdoors", "Furniture"]))
    assert out.tolist() == ["Electronics", "Home & Kitchen", "Home & Kitchen", "Sports & Outdoors", "Furniture"]


# -------------------------------------------------------------------- customers
def test_customers_are_cleaned_and_kept(as_of):
    raw = make_raw("customers", [cust(first_name="  NIMAL ", last_name="de   zoysa", email=" Nimal@Example.COM ",
                                      city="colombo ", registration_date="15/03/2025")])
    result = t.transform_customers(raw, as_of)
    row = result.valid.iloc[0]
    assert (row.first_name, row.last_name, row.email, row.city) == ("Nimal", "De Zoysa", "nimal@example.com", "Colombo")
    assert row.registration_date == date(2025, 3, 15)
    assert result.fixes["dates_converted_to_iso"] == 1 and result.fixes["text_values_standardised"] >= 3
    assert result.rejected.empty


@pytest.mark.parametrize("change, code", [
    ({"email": ""}, "missing_value"), ({"first_name": "  "}, "missing_value"), ({"city": "N/A"}, "missing_value"),
    ({"email": "john.doe@"}, "invalid_email"), ({"registration_date": "2025-02-30"}, "invalid_date"),
    ({"registration_date": "1900-01-01"}, "out_of_range"), ({"registration_date": "2031-01-01"}, "future_date"),
    ({"customer_id": "ABC"}, "invalid_integer"), ({"customer_id": "12.5"}, "invalid_integer"),
    ({"customer_id": "-4"}, "out_of_range"), ({"first_name": "x" * 51}, "value_too_long"),
])
def test_invalid_customers_are_rejected_with_reason(as_of, change, code):
    result = t.transform_customers(make_raw("customers", [cust(**change)]), as_of)
    assert result.valid.empty
    assert code in result.rejected.iloc[0]["reject_reasons"]


def test_rejected_rows_keep_raw_values_and_source_line(as_of):
    raw = make_raw("customers", [cust(), cust(customer_id="2", email="bad", city="  kandy  ")])
    result = t.transform_customers(raw, as_of)
    rejected = result.rejected.iloc[0]
    assert rejected["source_row"] == 3
    assert rejected["email"] == "bad" and rejected["city"] == "  kandy  "     # untouched original text


def test_all_reasons_for_one_row_are_recorded(as_of):
    result = t.transform_customers(make_raw("customers", [cust(email="bad", registration_date="nope", city="")]), as_of)
    reasons = result.rejected.iloc[0]["reject_reasons"]
    assert "invalid_email" in reasons and "invalid_date" in reasons and "missing_value: city" in reasons


def test_duplicate_customers_exact_conflicting_and_email(as_of):
    raw = make_raw("customers", [
        cust(),                                                     # kept
        cust(),                                                     # exact duplicate
        cust(email="other@example.com"),                            # same id, different data
        cust(customer_id="2", email="NIMAL@example.com"),           # new id, email already used
        cust(customer_id="3", email="third@example.com"),           # fine
    ])
    result = t.transform_customers(raw, as_of)
    assert result.valid["customer_id"].tolist() == [1, 3]
    reasons = result.rejected["reject_reasons"].tolist()
    assert reasons[0].startswith("duplicate_exact") and reasons[1].startswith("duplicate_key")
    assert reasons[2].startswith("duplicate_email")


def test_valid_copy_wins_over_an_invalid_earlier_copy(as_of):
    raw = make_raw("customers", [cust(email="broken"), cust()])
    result = t.transform_customers(raw, as_of)
    assert result.valid["source_row"].tolist() == [3]
    assert len(result.rejected) == 1


def test_counts_reconcile(as_of):
    raw = make_raw("customers", [cust(), cust(email=""), cust(customer_id="2", email="b@example.com")])
    result = t.transform_customers(raw, as_of)
    assert len(result.valid) + len(result.rejected) == result.input_rows == 3


def test_empty_input_is_handled(as_of):
    result = t.transform_customers(make_raw("customers", []), as_of)
    assert result.valid.empty and result.rejected.empty


# ----------------------------------------------------------------------- products
def prod(**kw):
    base = {"product_id": "1", "product_name": "Wireless Mouse", "category": "Electronics", "price": "3490.00", "stock_quantity": "25"}
    base.update(kw)
    return base


def test_products_are_normalised():
    result = t.transform_products(make_raw("products", [prod(product_name="  Wireless   Mouse ", category="ELECTRONICS",
                                                            price="LKR 3,490.00", stock_quantity="25.0")]))
    row = result.valid.iloc[0]
    assert (row.product_name, row.category, row.price, row.stock_quantity) == ("Wireless Mouse", "Electronics", 3490.0, 25)
    assert result.fixes["numbers_reformatted"] == 2


@pytest.mark.parametrize("change, code", [
    ({"price": "-1500"}, "out_of_range"), ({"price": "0"}, "out_of_range"), ({"price": "free"}, "invalid_number"),
    ({"category": "Furniture"}, "invalid_value"), ({"category": ""}, "missing_value"),
    ({"stock_quantity": "-5"}, "out_of_range"), ({"stock_quantity": "many"}, "invalid_integer"),
    ({"product_name": ""}, "missing_value"), ({"price": "99999999"}, "out_of_range"),
])
def test_invalid_products_are_rejected(change, code):
    result = t.transform_products(make_raw("products", [prod(**change)]))
    assert result.valid.empty and code in result.rejected.iloc[0]["reject_reasons"]


def test_duplicate_product_name_is_case_insensitive():
    raw = make_raw("products", [prod(), prod(product_id="2", product_name="WIRELESS MOUSE")])
    result = t.transform_products(raw)
    assert result.valid["product_id"].tolist() == [1]
    assert result.rejected.iloc[0]["reject_reasons"].startswith("duplicate_name")


# ------------------------------------------------------------------------ orders
@pytest.fixture
def customers_valid(as_of):
    raw = make_raw("customers", [cust(customer_id="1", registration_date="2025-03-01"),
                                 cust(customer_id="2", email="b@example.com", registration_date="2025-06-01")])
    return t.transform_customers(raw, as_of).valid


def order(**kw):
    base = {"order_id": "10", "customer_id": "1", "order_date": "2025-04-01", "order_status": "Completed"}
    base.update(kw)
    return base


def run_orders(rows, customers, as_of, rejected_ids=frozenset()):
    return t.transform_orders(make_raw("orders", rows), customers, set(rejected_ids), as_of)


def test_orders_are_cleaned(customers_valid, as_of):
    result = run_orders([order(order_status=" completed", order_date="01/04/2025")], customers_valid, as_of)
    row = result.valid.iloc[0]
    assert row.order_status == "Completed" and row.order_date == date(2025, 4, 1)
    assert result.fixes == {"text_values_standardised": 1, "dates_converted_to_iso": 1}


@pytest.mark.parametrize("change, code", [
    ({"order_date": "2026-02-30"}, "invalid_date"), ({"order_date": ""}, "missing_value"),
    ({"order_date": "2031-01-01"}, "future_date"), ({"order_status": "Delivered"}, "invalid_value"),
    ({"order_status": ""}, "missing_value"), ({"customer_id": ""}, "missing_value"),
    ({"customer_id": "99999"}, "fk_missing_parent"), ({"customer_id": "abc"}, "invalid_integer"),
    ({"order_date": "2025-05-15", "customer_id": "2"}, "business_rule"),
])
def test_invalid_orders_are_rejected(customers_valid, as_of, change, code):
    result = run_orders([order(**change)], customers_valid, as_of)
    assert result.valid.empty and code in result.rejected.iloc[0]["reject_reasons"]


def test_order_for_rejected_customer_says_so(customers_valid, as_of):
    result = run_orders([order(customer_id="77")], customers_valid, as_of, rejected_ids={77})
    assert result.rejected.iloc[0]["reject_reasons"].startswith("fk_rejected_parent")


def test_duplicate_orders(customers_valid, as_of):
    result = run_orders([order(), order(), order(order_status="Returned")], customers_valid, as_of)
    assert len(result.valid) == 1
    assert [r.split(":")[0] for r in result.rejected["reject_reasons"]] == ["duplicate_exact", "duplicate_key"]


# ------------------------------------------------------------------ order details
@pytest.fixture
def parents(customers_valid, as_of):
    orders = run_orders([order(order_id="10"), order(order_id="11", order_date="2025-04-02")], customers_valid, as_of).valid
    products = t.transform_products(make_raw("products", [prod(), prod(product_id="2", product_name="Cable", price="1000")])).valid
    return orders, products


def line(**kw):
    base = {"order_detail_id": "1", "order_id": "10", "product_id": "1", "quantity": "2", "unit_price": "3490.00"}
    base.update(kw)
    return base


def run_lines(rows, parents, rejected_orders=frozenset(), rejected_products=frozenset()):
    orders, products = parents
    return t.transform_order_details(make_raw("order_details", rows), orders, set(rejected_orders), products, set(rejected_products))


def test_valid_lines_and_number_cleaning(parents):
    result = run_lines([line(quantity="3.0", unit_price="Rs. 3,490.00")], parents)
    assert result.valid.iloc[0].quantity == 3 and result.valid.iloc[0].unit_price == 3490.0
    assert result.fixes["numbers_reformatted"] == 2


@pytest.mark.parametrize("change, code", [
    ({"quantity": "-2"}, "out_of_range"), ({"quantity": "0"}, "out_of_range"), ({"quantity": "two"}, "invalid_integer"),
    ({"quantity": "2.5"}, "invalid_integer"), ({"quantity": "5000"}, "out_of_range"), ({"quantity": ""}, "missing_value"),
    ({"unit_price": "-250"}, "out_of_range"), ({"unit_price": "0"}, "out_of_range"), ({"unit_price": "abc"}, "invalid_number"),
    ({"unit_price": ""}, "missing_value"), ({"unit_price": "5000"}, "business_rule"),
    ({"product_id": "9999"}, "fk_missing_parent"), ({"product_id": ""}, "missing_value"),
    ({"order_id": "99999"}, "fk_missing_parent"),
])
def test_invalid_lines_are_rejected(parents, change, code):
    result = run_lines([line(**change)], parents)
    assert result.valid.empty and code in result.rejected.iloc[0]["reject_reasons"]


def test_lines_of_rejected_parents_are_rejected_with_explanation(parents):
    result = run_lines([line(order_id="55"), line(order_detail_id="2", product_id="66")], parents,
                       rejected_orders={55}, rejected_products={66})
    assert all(r.startswith("fk_rejected_parent") for r in result.rejected["reject_reasons"])


def test_duplicate_lines(parents):
    rows = [line(), line(), line(quantity="9"), line(order_detail_id="2")]    # 3rd: same id new data; 4th: same order+product
    result = run_lines(rows, parents)
    assert len(result.valid) == 1
    assert [r.split(":")[0] for r in result.rejected["reject_reasons"]] == ["duplicate_exact", "duplicate_key", "duplicate_order_product"]


def test_warnings_for_heavy_discount_and_orders_without_lines(parents):
    result = run_lines([line(unit_price="2000.00")], parents)         # 43% below list: kept but flagged
    assert len(result.valid) == 1
    assert result.warnings == {"lines_priced_over_30pct_below_list": 1, "valid_orders_with_no_valid_lines": 1}


# -------------------------------------------------------------------------- misc
def test_malformed_rows_frame_and_rejected_id_set():
    from src.extract import MalformedRow
    frame = t.malformed_rows_frame([MalformedRow(7, 7, 6, "a,b,c,d,e,f,g")], ["x", "y"])
    assert frame.iloc[0]["source_row"] == 7 and frame.iloc[0]["reject_reasons"].startswith("malformed_row: expected 6 fields, found 7")
    rejected = pd.DataFrame({"customer_id": ["5", "abc", " 6 "]})
    valid = pd.DataFrame({"customer_id": [6]})
    assert t.rejected_id_set(rejected, "customer_id", valid) == {5}
