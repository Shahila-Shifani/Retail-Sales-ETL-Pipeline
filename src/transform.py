"""Transformation: clean, convert and validate each table.

Each transform_* function takes the raw strings for one table and returns a
TableResult with a typed `valid` frame (ready to load) and a `rejected` frame
that keeps the original raw values, the source line number and every reason
the row failed. Row counts always reconcile: valid + rejected = input rows.

Tables are transformed in dependency order. Orders are checked against the
valid customers, and order lines against the valid orders and products, so a
child row whose parent was rejected is rejected too, with a reason that says so.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

import numpy as np
import pandas as pd

from src import validate as v
from src.logger import get_logger

log = get_logger("transform")

# ----------------------------------------------------------------------- rules
MISSING_TOKENS = {"", "null", "none", "n/a", "na", "nan", "nil", "-", "--", "#n/a"}
MIN_DATE = date(2015, 1, 1)           # earlier dates are treated as data entry errors
MAX_ID = 4_294_967_295                # INT UNSIGNED
MAX_PRICE = 5_000_000.0
MAX_QUANTITY = 1_000
MAX_STOCK = 100_000
CATEGORIES = ["Electronics", "Home & Kitchen", "Fashion", "Grocery", "Sports & Outdoors", "Stationery & Office"]
ORDER_STATUSES = ["Pending", "Shipped", "Completed", "Cancelled", "Returned"]
DISCOUNT_WARNING_RATIO = 0.70         # lines priced below 70% of list price are flagged, not rejected

# Day-first is assumed for dd/mm/yyyy (the data comes from Sri Lanka). Month-first is not accepted.
DATE_FORMATS = ["%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%b %d, %Y", "%B %d, %Y", "%d %b %Y"]

CUSTOMER_COLUMNS = ["customer_id", "first_name", "last_name", "email", "city", "registration_date"]
PRODUCT_COLUMNS = ["product_id", "product_name", "category", "price", "stock_quantity"]
ORDER_COLUMNS = ["order_id", "customer_id", "order_date", "order_status"]
ORDER_DETAIL_COLUMNS = ["order_detail_id", "order_id", "product_id", "quantity", "unit_price"]


@dataclass
class TableResult:
    table: str
    input_rows: int
    valid: pd.DataFrame
    rejected: pd.DataFrame
    fixes: dict[str, int] = field(default_factory=dict)       # values corrected in rows that were kept
    warnings: dict[str, int] = field(default_factory=dict)    # flagged but not rejected


# --------------------------------------------------------------- cleaning tools
def standardise_column_name(name: str) -> str:
    """'Customer ID ' -> 'customer_id'."""
    return re.sub(r"[^0-9a-z]+", "_", name.replace("\ufeff", "").strip().lower()).strip("_")


def clean_whitespace(series: pd.Series) -> pd.Series:
    """Trim, collapse repeated spaces and turn placeholder tokens such as 'N/A' into ''."""
    text = series.fillna("").astype(str).str.replace(r"\s+", " ", regex=True).str.strip()
    return text.mask(text.str.casefold().isin(MISSING_TOKENS), "")


def _parse_one_date(text: str):
    if not text:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_date(series: pd.Series) -> pd.Series:
    """Parse text dates using DATE_FORMATS only. Anything else (including 2025-02-30) becomes NaT."""
    parsed = [_parse_one_date(t) for t in series.fillna("").astype(str).str.strip()]
    return pd.to_datetime(pd.Series(parsed, index=series.index, dtype=object), errors="coerce")


_INT_PATTERN = re.compile(r"^[+-]?\d+(\.0+)?$")
_MONEY_PATTERN = re.compile(r"^[+-]?\d+(\.\d{1,2})?$")


def parse_int(series: pd.Series) -> pd.Series:
    """Whole numbers only ('3' and '3.0' are fine, '2.5' and 'two' are not). Returns float64 with NaN for failures."""
    def convert(text: str) -> float:
        return float(text) if text and _INT_PATTERN.match(text) else np.nan
    return series.fillna("").astype(str).str.strip().map(convert).astype("float64")


def parse_money(series: pd.Series) -> pd.Series:
    """'LKR 1,250.00', 'Rs. 1250' and '1250.5' -> number. More than two decimals or other text -> NaN."""
    def convert(text: str) -> float:
        text = re.sub(r"(?i)^(lkr|rs\.?)\s*", "", text.strip()).replace(",", "").replace(" ", "")
        return float(text) if text and _MONEY_PATTERN.match(text) else np.nan
    return series.fillna("").astype(str).map(convert).astype("float64")


def canonical_category(series: pd.Series) -> pd.Series:
    """Map spelling/case variants onto the allowed category names; unknown values are left as they are."""
    def normal(text: str) -> str:
        return re.sub(r"\s*&\s*|\s+and\s+", " & ", text.casefold()).strip()
    lookup = {normal(name): name for name in CATEGORIES}
    return series.map(lambda t: lookup.get(normal(t), t))


# ------------------------------------------------------------------ bookkeeping
def _count_changed(raw: pd.Series, final: pd.Series) -> int:
    return int((raw.fillna("").astype(str).str.strip() != final.astype(str)).sum())


def _rejected_frame(raw: pd.DataFrame, reasons: pd.Series, columns: list[str]) -> pd.DataFrame:
    mask = reasons != ""
    out = raw.loc[mask, ["source_row", *columns]].copy()
    out.insert(1, "reject_reasons", reasons[mask])
    return out.reset_index(drop=True)


def malformed_rows_frame(malformed: list, columns: list[str]) -> pd.DataFrame:
    """Rejected-format rows for lines the extractor could not split into the right number of fields."""
    records = []
    for row in malformed:
        record = {"source_row": row.line_number,
                  "reject_reasons": f"malformed_row: expected {row.expected_fields} fields, found {row.field_count}: {row.content}"}
        record.update({c: "" for c in columns})
        records.append(record)
    return pd.DataFrame(records, columns=["source_row", "reject_reasons", *columns])


def rejected_id_set(rejected: pd.DataFrame, column: str, valid: pd.DataFrame) -> set[int]:
    """IDs that only appear in rejected rows. Used so child rows can say 'parent was rejected'."""
    if rejected.empty:
        return set()
    ids = parse_int(clean_whitespace(rejected[column])).dropna().astype("int64")
    return set(ids) - set(valid[column])


def _finish(table: str, raw: pd.DataFrame, reasons: pd.Series, candidates: pd.DataFrame,
            columns: list[str], fixes: dict, warnings: dict | None = None) -> TableResult:
    ok_index = candidates.index[reasons.loc[candidates.index] == ""]
    valid = candidates.loc[ok_index].reset_index(drop=True)
    rejected = _rejected_frame(raw, reasons, columns)
    assert len(valid) + len(rejected) == len(raw), f"{table}: row counts do not reconcile"
    return TableResult(table, len(raw), valid, rejected, fixes, warnings or {})


def _empty_reasons(raw: pd.DataFrame) -> pd.Series:
    return pd.Series("", index=raw.index, dtype=object)


def _fill(reasons: pd.Series, like: pd.DataFrame) -> pd.Series:
    return reasons.reindex(like.index, fill_value="")


# -------------------------------------------------------------------- customers
def transform_customers(raw: pd.DataFrame, as_of: date) -> TableResult:
    clean = pd.DataFrame({c: clean_whitespace(raw[c]) for c in CUSTOMER_COLUMNS}, index=raw.index)
    for name_column in ("first_name", "last_name", "city"):
        clean[name_column] = clean[name_column].str.title()
    clean["email"] = clean["email"].str.lower()

    ids = parse_int(clean["customer_id"])
    dates = parse_date(clean["registration_date"])

    reasons = v.combine_reasons(
        v.required(clean, CUSTOMER_COLUMNS),
        v.invalid_conversion(clean["customer_id"], ids, "customer_id", "integer"),
        v.in_range(ids, 1, MAX_ID, "customer_id"),
        v.max_length(clean["first_name"], 50, "first_name"),
        v.max_length(clean["last_name"], 50, "last_name"),
        v.max_length(clean["city"], 60, "city"),
        v.max_length(clean["email"], 120, "email"),
        v.valid_email(clean["email"]),
        v.invalid_conversion(clean["registration_date"], dates, "registration_date", "date"),
        v.date_in_range(dates, MIN_DATE, as_of, "registration_date"),
    )

    ok = reasons == ""
    cand = pd.DataFrame({
        "source_row": raw["source_row"], "customer_id": ids, "first_name": clean["first_name"],
        "last_name": clean["last_name"], "email": clean["email"], "city": clean["city"],
        "registration_date": dates.dt.date,
    })[ok].copy()
    cand["customer_id"] = cand["customer_id"].astype("int64")

    same_id = v.find_duplicates(cand, ["customer_id"], "duplicate_key", "customer_id",
                                compare_columns=["first_name", "last_name", "email", "city", "registration_date"])
    remaining = cand[same_id == ""]
    same_email = v.find_duplicates(remaining, ["email"], "duplicate_email", "email")
    reasons = v.combine_reasons(reasons, _fill(same_id, raw), _fill(same_email, raw))

    result = _finish("customers", raw, reasons, cand, CUSTOMER_COLUMNS, fixes={})
    kept = raw.loc[raw["source_row"].isin(result.valid["source_row"])]
    result.fixes = {
        "text_values_standardised": sum(
            _count_changed(kept[c], result.valid[c].set_axis(kept.index)) for c in ("first_name", "last_name", "email", "city")),
        "dates_converted_to_iso": int((~kept["registration_date"].str.strip().str.match(r"^\d{4}-\d{2}-\d{2}$")).sum()),
    }
    return result


# --------------------------------------------------------------------- products
def transform_products(raw: pd.DataFrame) -> TableResult:
    clean = pd.DataFrame({c: clean_whitespace(raw[c]) for c in PRODUCT_COLUMNS}, index=raw.index)
    clean["category"] = canonical_category(clean["category"])

    ids = parse_int(clean["product_id"])
    prices = parse_money(clean["price"])
    stock = parse_int(clean["stock_quantity"])

    reasons = v.combine_reasons(
        v.required(clean, PRODUCT_COLUMNS),
        v.invalid_conversion(clean["product_id"], ids, "product_id", "integer"),
        v.in_range(ids, 1, MAX_ID, "product_id"),
        v.max_length(clean["product_name"], 100, "product_name"),
        v.allowed_values(clean["category"], CATEGORIES, "category"),
        v.invalid_conversion(clean["price"], prices, "price", "number"),
        v.in_range(prices, 0.01, MAX_PRICE, "price"),
        v.invalid_conversion(clean["stock_quantity"], stock, "stock_quantity", "integer"),
        v.in_range(stock, 0, MAX_STOCK, "stock_quantity"),
    )

    ok = reasons == ""
    cand = pd.DataFrame({
        "source_row": raw["source_row"], "product_id": ids, "product_name": clean["product_name"],
        "category": clean["category"], "price": prices.round(2), "stock_quantity": stock,
    })[ok].copy()
    cand["product_id"] = cand["product_id"].astype("int64")
    cand["stock_quantity"] = cand["stock_quantity"].astype("int64")
    cand["_name_key"] = cand["product_name"].str.casefold()

    same_id = v.find_duplicates(cand, ["product_id"], "duplicate_key", "product_id",
                                compare_columns=["product_name", "category", "price", "stock_quantity"])
    remaining = cand[same_id == ""]
    same_name = v.find_duplicates(remaining, ["_name_key"], "duplicate_name", "product_name")
    reasons = v.combine_reasons(reasons, _fill(same_id, raw), _fill(same_name, raw))

    result = _finish("products", raw, reasons, cand.drop(columns="_name_key"), PRODUCT_COLUMNS, fixes={})
    kept = raw.loc[raw["source_row"].isin(result.valid["source_row"])]
    result.fixes = {
        "text_values_standardised": _count_changed(kept["product_name"], result.valid["product_name"].set_axis(kept.index))
        + _count_changed(kept["category"], result.valid["category"].set_axis(kept.index)),
        "numbers_reformatted": int(kept["price"].str.contains(r"[A-Za-z,\s]").sum()
                                   + kept["stock_quantity"].str.contains(r"\.").sum()),
    }
    return result


# ----------------------------------------------------------------------- orders
def transform_orders(raw: pd.DataFrame, customers: pd.DataFrame, rejected_customer_ids: set[int],
                     as_of: date) -> TableResult:
    clean = pd.DataFrame({c: clean_whitespace(raw[c]) for c in ORDER_COLUMNS}, index=raw.index)
    clean["order_status"] = clean["order_status"].str.title()

    order_ids = parse_int(clean["order_id"])
    customer_ids = parse_int(clean["customer_id"])
    dates = parse_date(clean["order_date"])

    registration_lookup = customers_registration(customers)
    registration = pd.to_datetime(customer_ids.map(
        lambda c: registration_lookup.get(int(c)) if pd.notna(c) else None), errors="coerce")

    reasons = v.combine_reasons(
        v.required(clean, ORDER_COLUMNS),
        v.invalid_conversion(clean["order_id"], order_ids, "order_id", "integer"),
        v.in_range(order_ids, 1, MAX_ID, "order_id"),
        v.invalid_conversion(clean["customer_id"], customer_ids, "customer_id", "integer"),
        v.invalid_conversion(clean["order_date"], dates, "order_date", "date"),
        v.date_in_range(dates, MIN_DATE, as_of, "order_date"),
        v.allowed_values(clean["order_status"], ORDER_STATUSES, "order_status"),
        v.foreign_key(customer_ids, set(customers["customer_id"]), rejected_customer_ids, "customer_id", "customer"),
        v.not_before(dates, registration, "order_date", "the customer's registration_date"),
    )

    ok = reasons == ""
    cand = pd.DataFrame({
        "source_row": raw["source_row"], "order_id": order_ids, "customer_id": customer_ids,
        "order_date": dates.dt.date, "order_status": clean["order_status"],
    })[ok].copy()
    cand[["order_id", "customer_id"]] = cand[["order_id", "customer_id"]].astype("int64")

    same_id = v.find_duplicates(cand, ["order_id"], "duplicate_key", "order_id",
                                compare_columns=["customer_id", "order_date", "order_status"])
    reasons = v.combine_reasons(reasons, _fill(same_id, raw))

    result = _finish("orders", raw, reasons, cand, ORDER_COLUMNS, fixes={})
    kept = raw.loc[raw["source_row"].isin(result.valid["source_row"])]
    result.fixes = {
        "text_values_standardised": _count_changed(kept["order_status"], result.valid["order_status"].set_axis(kept.index)),
        "dates_converted_to_iso": int((~kept["order_date"].str.strip().str.match(r"^\d{4}-\d{2}-\d{2}$")).sum()),
    }
    return result


def customers_registration(customers: pd.DataFrame) -> dict[int, date]:
    return dict(zip(customers["customer_id"], customers["registration_date"]))


# ---------------------------------------------------------------- order details
def transform_order_details(raw: pd.DataFrame, orders: pd.DataFrame, rejected_order_ids: set[int],
                            products: pd.DataFrame, rejected_product_ids: set[int]) -> TableResult:
    clean = pd.DataFrame({c: clean_whitespace(raw[c]) for c in ORDER_DETAIL_COLUMNS}, index=raw.index)

    detail_ids = parse_int(clean["order_detail_id"])
    order_ids = parse_int(clean["order_id"])
    product_ids = parse_int(clean["product_id"])
    quantities = parse_int(clean["quantity"])
    prices = parse_money(clean["unit_price"])

    list_price_lookup = dict(zip(products["product_id"], products["price"]))
    list_prices = product_ids.map(lambda p: list_price_lookup.get(int(p)) if pd.notna(p) else None).astype("float64")

    reasons = v.combine_reasons(
        v.required(clean, ORDER_DETAIL_COLUMNS),
        v.invalid_conversion(clean["order_detail_id"], detail_ids, "order_detail_id", "integer"),
        v.in_range(detail_ids, 1, MAX_ID, "order_detail_id"),
        v.invalid_conversion(clean["order_id"], order_ids, "order_id", "integer"),
        v.invalid_conversion(clean["product_id"], product_ids, "product_id", "integer"),
        v.invalid_conversion(clean["quantity"], quantities, "quantity", "integer"),
        v.in_range(quantities, 1, MAX_QUANTITY, "quantity"),
        v.invalid_conversion(clean["unit_price"], prices, "unit_price", "number"),
        v.in_range(prices, 0.01, MAX_PRICE, "unit_price"),
        v.foreign_key(order_ids, set(orders["order_id"]), rejected_order_ids, "order_id", "order"),
        v.foreign_key(product_ids, set(products["product_id"]), rejected_product_ids, "product_id", "product"),
        v.not_above(prices, list_prices, "unit_price", "the product's list price"),
    )

    ok = reasons == ""
    cand = pd.DataFrame({
        "source_row": raw["source_row"], "order_detail_id": detail_ids, "order_id": order_ids,
        "product_id": product_ids, "quantity": quantities, "unit_price": prices.round(2),
    })[ok].copy()
    cand[["order_detail_id", "order_id", "product_id", "quantity"]] = \
        cand[["order_detail_id", "order_id", "product_id", "quantity"]].astype("int64")

    same_id = v.find_duplicates(cand, ["order_detail_id"], "duplicate_key", "order_detail_id",
                                compare_columns=["order_id", "product_id", "quantity", "unit_price"])
    remaining = cand[same_id == ""]
    same_pair = v.find_duplicates(remaining, ["order_id", "product_id"], "duplicate_order_product", "(order_id, product_id)")
    reasons = v.combine_reasons(reasons, _fill(same_id, raw), _fill(same_pair, raw))

    result = _finish("order_details", raw, reasons, cand, ORDER_DETAIL_COLUMNS, fixes={})
    kept = raw.loc[raw["source_row"].isin(result.valid["source_row"])]
    discounted = result.valid.apply(
        lambda r: r["unit_price"] < DISCOUNT_WARNING_RATIO * list_price_lookup[r["product_id"]], axis=1) \
        if not result.valid.empty else pd.Series(dtype=bool)
    result.fixes = {
        "numbers_reformatted": int(kept["unit_price"].str.contains(r"[A-Za-z,\s]").sum()
                                   + kept["quantity"].str.contains(r"\.").sum()),
    }
    result.warnings = {
        "lines_priced_over_30pct_below_list": int(discounted.sum()),
        "valid_orders_with_no_valid_lines": int(len(set(orders["order_id"]) - set(result.valid["order_id"]))),
    }
    return result
