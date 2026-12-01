"""Generate the raw CSV files with deliberately introduced data quality problems.

    python scripts/generate_raw_data.py [--out data/raw] [--seed 20260701]

A seeded random generator builds a clean retail dataset first (customers, products,
orders, order lines that obey every business rule). Faults are then injected on top
and each one is written to fault_manifest.json with its table, line number in the
CSV, the fault type and what the pipeline should do with it:

    expect = "reject"  -> the row must end up in the rejected file, with `code` in its reasons
    expect = "clean"   -> the row must be kept, and the listed columns must equal `expected`

Faults on customers and products are put on records that have no real orders, so a
rejected customer or product cannot cascade into the clean data by accident.
Everything is reproducible: the same seed gives byte-identical files.
"""
from __future__ import annotations

import argparse
import csv
import json
import random
from datetime import date, timedelta
from pathlib import Path

SEED = 20260701
AS_OF = date(2026, 6, 30)       # end of the generated order history

HEADERS = {
    "customers": ["Customer ID", "First Name", "Last Name", "Email", "City", "Registration Date"],
    "products": ["product_id", "product_name", "category", "price", "stock_quantity"],
    "orders": ["Order ID", "Customer ID", "Order Date", "Order Status"],
    "order_details": ["Order Detail ID", "Order ID", "Product ID", "Quantity", "Unit Price"],
}
COLUMNS = {
    "customers": ["customer_id", "first_name", "last_name", "email", "city", "registration_date"],
    "products": ["product_id", "product_name", "category", "price", "stock_quantity"],
    "orders": ["order_id", "customer_id", "order_date", "order_status"],
    "order_details": ["order_detail_id", "order_id", "product_id", "quantity", "unit_price"],
}
KEY = {"customers": "customer_id", "products": "product_id", "orders": "order_id", "order_details": "order_detail_id"}
FILES = {"customers": "customers_raw.csv", "products": "products_raw.csv",
         "orders": "orders_raw.csv", "order_details": "order_details_raw.csv"}

FIRST_NAMES = ["Nimal", "Kasun", "Chamara", "Dilshan", "Ruwan", "Sampath", "Tharindu", "Nuwan", "Isuru", "Lahiru",
               "Amal", "Buddhika", "Hasitha", "Janaka", "Prasad", "Roshan", "Sanjaya", "Dinesh", "Kumar", "Arjun",
               "Ayesha", "Nadeesha", "Sachini", "Thilini", "Dilani", "Madhavi", "Kavindi", "Hiruni", "Ishara",
               "Piumi", "Shanika", "Anushka", "Fathima", "Priya", "Lakshmi", "Nirmala", "Yasodha", "Menaka"]
LAST_NAMES = ["Perera", "Fernando", "Silva", "Jayawardena", "Bandara", "Wickramasinghe", "Gunasekara", "Rajapaksa",
              "Senanayake", "Dissanayake", "Herath", "Karunaratne", "Abeysekera", "Weerasinghe", "Samarasinghe",
              "Ratnayake", "Pathirana", "Amarasinghe", "Liyanage", "Gamage", "Mendis", "De Zoysa", "Ekanayake",
              "Tennakoon", "Sivakumar", "Rajendran", "Nadarajah", "Mohamed", "Jayasuriya", "Wijesinghe"]
CITIES = [("Colombo", 30), ("Kandy", 13), ("Galle", 10), ("Negombo", 9), ("Gampaha", 8), ("Kurunegala", 7),
          ("Jaffna", 6), ("Matara", 6), ("Kalutara", 5), ("Ratnapura", 4), ("Anuradhapura", 4),
          ("Batticaloa", 3), ("Nuwara Eliya", 3), ("Trincomalee", 2)]
PRODUCTS = [
    ("Wireless Mouse", "Electronics", 3490), ("Bluetooth Earbuds", "Electronics", 8990),
    ("USB-C Charging Cable", "Electronics", 1290), ("Power Bank 20000mAh", "Electronics", 6490),
    ("Mechanical Keyboard", "Electronics", 14900), ("27-inch Monitor", "Electronics", 54900),
    ("Portable SSD 1TB", "Electronics", 28500), ("Smart LED Bulb", "Electronics", 1590),
    ("Electric Kettle 1.7L", "Home & Kitchen", 6900), ("Rice Cooker 1.8L", "Home & Kitchen", 11500),
    ("Non-Stick Frying Pan", "Home & Kitchen", 3200), ("Stainless Steel Water Bottle", "Home & Kitchen", 1850),
    ("Air Fryer 4L", "Home & Kitchen", 24900), ("Cotton Bed Sheet Set", "Home & Kitchen", 5400),
    ("Food Storage Container Set", "Home & Kitchen", 2650), ("Blender 600W", "Home & Kitchen", 9800),
    ("Men's Cotton T-Shirt", "Fashion", 1950), ("Women's Linen Shirt", "Fashion", 3900),
    ("Denim Jeans", "Fashion", 6500), ("Canvas Sneakers", "Fashion", 7800), ("Leather Wallet", "Fashion", 4200),
    ("Cotton Sarong", "Fashion", 2800), ("Backpack 15L", "Fashion", 5900), ("Sunglasses", "Fashion", 3600),
    ("Ceylon Black Tea 400g", "Grocery", 1250), ("Coconut Oil 1L", "Grocery", 1650),
    ("Basmati Rice 5kg", "Grocery", 2950), ("Cashew Nuts 250g", "Grocery", 1850),
    ("Ground Spice Mix 200g", "Grocery", 650), ("Instant Coffee 200g", "Grocery", 1980),
    ("Dark Chocolate 100g", "Grocery", 720), ("Yoga Mat", "Sports & Outdoors", 4500),
    ("Cricket Bat Kashmir Willow", "Sports & Outdoors", 12500), ("Badminton Racket Set", "Sports & Outdoors", 6800),
    ("Running Shoes", "Sports & Outdoors", 14900), ("Dumbbell Set 10kg", "Sports & Outdoors", 8900),
    ("Skipping Rope", "Sports & Outdoors", 950), ("A4 Notebook Pack of 5", "Stationery & Office", 1450),
    ("Gel Pen Box of 12", "Stationery & Office", 890), ("Desk Organizer", "Stationery & Office", 2400),
    ("Scientific Calculator", "Stationery & Office", 5200), ("Highlighter Set", "Stationery & Office", 780),
    ("Laptop Sleeve 15 inch", "Stationery & Office", 3400), ("Camping Torch", "Sports & Outdoors", 2100),
    ("Whiteboard 60x90cm", "Stationery & Office", 6900), ("Wall Clock", "Home & Kitchen", 2300),
    ("Notebook Stand", "Electronics", 3100), ("Travel Mug", "Home & Kitchen", 1700),
]
N_SELLABLE = 37          # products 1..37 appear on orders; 38..45 are kept free for fault injection
N_BASE_CUSTOMERS = 210
N_ORDERING_CUSTOMERS = 160
N_BASE_ORDERS = 420


class Row:
    """One CSV row: canonical column values (strings) plus an optional manifest tag."""
    def __init__(self, values: dict, tag: dict | None = None, malformed: bool = False):
        self.values, self.tag, self.malformed = values, tag, malformed

    def copy(self) -> "Row":
        return Row(dict(self.values))


def pick(rng: random.Random, weighted):
    items, weights = zip(*weighted)
    return rng.choices(items, weights=weights, k=1)[0]


def build_clean(rng: random.Random):
    # customers
    ids = list(range(1, N_BASE_CUSTOMERS + 1))
    ordering = set(rng.sample(ids, N_ORDERING_CUSTOMERS))
    customers = []
    for cid in ids:
        first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
        domain = rng.choice(["gmail.com", "yahoo.com", "outlook.com", "hotmail.com"])
        reg = date(2024, 9, 1) + timedelta(days=rng.randint(0, 570 if cid in ordering else 640))
        customers.append(Row({
            "customer_id": str(cid), "first_name": first, "last_name": last,
            "email": f"{first}.{last}{cid}@{domain}".lower().replace(" ", ""),
            "city": pick(rng, CITIES), "registration_date": reg.isoformat()}))
    # products
    products = [Row({"product_id": str(i), "product_name": n, "category": c, "price": f"{p:.2f}",
                     "stock_quantity": str(rng.randint(20, 300))}) for i, (n, c, p) in enumerate(PRODUCTS, start=1)]
    price_of = {i: float(PRODUCTS[i - 1][2]) for i in range(1, len(PRODUCTS) + 1)}
    # orders and lines
    reg_of = {int(c.values["customer_id"]): date.fromisoformat(c.values["registration_date"]) for c in customers}
    ordering_ids = sorted(ordering)
    days = [date(2025, 1, 1) + timedelta(days=d) for d in range((AS_OF - date(2025, 1, 1)).days + 1)]
    month_weight = {1: 1.0, 2: 0.9, 3: 1.0, 4: 1.4, 5: 0.9, 6: 0.9, 7: 1, 8: 1, 9: 1, 10: 1.1, 11: 1.3, 12: 1.7}
    dates = sorted(rng.choices(days, weights=[month_weight[d.month] for d in days], k=N_BASE_ORDERS))
    orders, details = [], []
    for oid, d in enumerate(dates, start=1):
        eligible = [c for c in ordering_ids if reg_of[c] <= d]
        cid = rng.choice(eligible)
        if d > AS_OF - timedelta(days=30):
            status = pick(rng, [("Pending", 35), ("Shipped", 45), ("Completed", 10), ("Cancelled", 10)])
        else:
            status = pick(rng, [("Completed", 84), ("Cancelled", 10), ("Returned", 6)])
        orders.append(Row({"order_id": str(oid), "customer_id": str(cid), "order_date": d.isoformat(), "order_status": status}))
        for pid in rng.sample(range(1, N_SELLABLE + 1), pick(rng, [(1, 35), (2, 30), (3, 20), (4, 10), (5, 5)])):
            price = price_of[pid]
            qty = pick(rng, [(1, 62), (2, 25), (3, 9), (4, 4)]) if price < 10000 else 1
            if rng.random() < 0.12:
                price = round(price * rng.choice([0.95, 0.90, 0.85]), 2)
            details.append(Row({"order_detail_id": str(len(details) + 1), "order_id": str(oid),
                                "product_id": str(pid), "quantity": str(qty), "unit_price": f"{price:.2f}"}))
    return customers, products, orders, details, ordering_ids, reg_of, price_of


def tag(fault: str, expect: str, code: str | None = None, expected: dict | None = None) -> dict:
    return {"fault": fault, "expect": expect, "code": code, "expected": expected or {}}


def insert_after(rows: list[Row], original: Row, new: Row, rng: random.Random) -> None:
    """Insert `new` somewhere after `original` so the original is the row that is kept."""
    position = next(i for i, r in enumerate(rows) if r is original)
    rows.insert(rng.randint(position + 1, len(rows)), new)


def inject_customers(rng, customers, ordering_ids, pool_ids):
    by_id = {int(c.values["customer_id"]): c for c in customers}
    pool = list(pool_ids)
    rng.shuffle(pool)
    take = lambda: by_id[pool.pop()]

    def mutate(n, fault, code, **changes):
        for _ in range(n):
            row = take()
            row.values.update({k: (f(row.values) if callable(f) else f) for k, f in changes.items()})
            row.tag = tag(fault, "reject", code)
            yield row

    list(mutate(3, "missing_email", "missing_value", email=""))
    list(mutate(2, "missing_first_name", "missing_value", first_name="  "))
    list(mutate(2, "missing_city", "missing_value", city="N/A"))
    for bad in ["john.doe@", "johndoe.example.com", "john@@example.com", "john doe@example.com", "@example.com", "john@example"]:
        list(mutate(1, "invalid_email", "invalid_email", email=bad))
    for bad in ["2025-02-30", "31/04/2025", "not a date", "2025-13-01", "0000-00-00"]:
        list(mutate(1, "invalid_date", "invalid_date", registration_date=bad))
    list(mutate(1, "date_before_2015", "out_of_range", registration_date="1900-01-01"))
    list(mutate(1, "future_date", "future_date", registration_date="2031-05-01"))
    list(mutate(1, "id_not_numeric", "invalid_integer", customer_id="ABC"))
    list(mutate(1, "id_not_whole_number", "invalid_integer", customer_id="12.5"))

    # text mess that should be cleaned, on customers who have orders
    chosen = rng.sample(ordering_ids, 22)
    for cid in chosen[:12]:
        row = by_id[cid]
        v = row.values
        expected = {k: v[k] for k in ("first_name", "last_name", "city", "email")}
        variants = rng.choice([
            lambda x: x.upper(), lambda x: x.lower(), lambda x: f"  {x}  ", lambda x: x.replace(" ", "   ")])
        v["first_name"], v["last_name"] = variants(v["first_name"]), variants(v["last_name"])
        v["city"] = f"{v['city'].lower()} "
        v["email"] = f" {v['email'].upper()}"
        row.tag = tag("inconsistent_text", "clean", expected=expected)
    for cid, style in zip(chosen[12:], ["%d/%m/%Y", "%Y/%m/%d", "%b %d, %Y", "%d-%m-%Y", "%d.%m.%Y"] * 2):
        row = by_id[cid]
        d = date.fromisoformat(row.values["registration_date"])
        row.tag = tag("date_format", "clean", expected={"registration_date": d.isoformat()})
        row.values["registration_date"] = d.strftime(style)

    # duplicates and conflicts (added rows, placed after the row they copy)
    source = rng.sample([c for c in customers if c.tag is None], 12)
    for original in source[:6]:
        dup = original.copy(); dup.tag = tag("exact_duplicate", "reject", "duplicate_exact")
        insert_after(customers, original, dup, rng)
    for original in source[6:9]:
        dup = original.copy(); dup.values["email"] = "changed." + dup.values["email"]
        dup.tag = tag("same_id_different_data", "reject", "duplicate_key")
        insert_after(customers, original, dup, rng)
    for n, original in enumerate(source[9:12]):
        dup = original.copy(); dup.values["customer_id"] = str(901 + n)
        dup.values["email"] = original.values["email"].upper()
        dup.tag = tag("duplicate_email_new_id", "reject", "duplicate_email")
        insert_after(customers, original, dup, rng)
    bad_line = customers[rng.randint(0, len(customers) - 1)].copy()
    bad_line.values["customer_id"] = "950"; bad_line.values["email"] = "extra.field@example.com"
    customers.insert(rng.randint(1, len(customers)), Row(bad_line.values, tag("extra_field", "reject", "malformed_row"), malformed=True))


def inject_products(rng, products, pool_product_ids):
    by_id = {int(p.values["product_id"]): p for p in products}
    ids = list(pool_product_ids)
    plan = [("negative_price", "out_of_range", {"price": "-1500"}), ("zero_price", "out_of_range", {"price": "0"}),
            ("price_not_numeric", "invalid_number", {"price": "free"}),
            ("unknown_category", "invalid_value", {"category": "Furniture"}),
            ("missing_category", "missing_value", {"category": ""}),
            ("negative_stock", "out_of_range", {"stock_quantity": "-5"}),
            ("stock_not_numeric", "invalid_integer", {"stock_quantity": "many"}),
            ("missing_name", "missing_value", {"product_name": ""})]
    for pid, (fault, code, change) in zip(ids, plan):
        by_id[pid].values.update(change); by_id[pid].tag = tag(fault, "reject", code)

    sellable = list(range(1, N_SELLABLE + 1)); rng.shuffle(sellable)
    for pid in sellable[:5]:
        row = by_id[pid]; price = float(row.values["price"])
        row.values["price"] = rng.choice([f"LKR {price:,.2f}", f"Rs. {price:,.0f}", f"Rs.{price:.0f}"])
        row.tag = tag("price_with_currency_text", "clean", expected={"price": f"{price:.2f}"})
    for pid in sellable[5:11]:
        row = by_id[pid]; real = row.values["category"]
        row.values["category"] = rng.choice([real.lower(), real.upper(), real.replace("&", "and"), f" {real}  "])
        row.tag = tag("category_spelling", "clean", expected={"category": real})
    for pid in sellable[11:15]:
        row = by_id[pid]; name = row.values["product_name"]
        row.values["product_name"] = f"  {name.replace(' ', '  ')} "
        row.tag = tag("extra_spaces_in_name", "clean", expected={"product_name": name})
    for pid in sellable[15:19]:
        row = by_id[pid]; stock = int(row.values["stock_quantity"])
        row.values["stock_quantity"] = f"{stock}.0"
        row.tag = tag("stock_as_decimal_text", "clean", expected={"stock_quantity": str(stock)})

    clean = [p for p in products if p.tag is None]
    for original in rng.sample(clean, 2):
        dup = original.copy(); dup.tag = tag("exact_duplicate", "reject", "duplicate_exact")
        insert_after(products, original, dup, rng)
    original = rng.choice([p for p in products if p.tag is None])
    dup = original.copy(); dup.values["price"] = "100.00"; dup.tag = tag("same_id_different_data", "reject", "duplicate_key")
    insert_after(products, original, dup, rng)
    original = rng.choice([p for p in products if p.tag is None])
    dup = original.copy(); dup.values["product_id"] = "901"; dup.values["product_name"] = original.values["product_name"].upper()
    dup.tag = tag("duplicate_name_new_id", "reject", "duplicate_name")
    insert_after(products, original, dup, rng)
    bad = products[0].copy(); bad.values["product_id"] = "951"; bad.values["product_name"] = "Extra Field Item"
    products.insert(rng.randint(1, len(products)), Row(bad.values, tag("extra_field", "reject", "malformed_row"), malformed=True))


def inject_orders_and_details(rng, orders, details, price_of, reg_of, ordering_ids, rejected_customer_id):
    base_orders = list(orders)
    base_details = list(details)
    next_detail = [5001]

    def add_line(for_order, pid=None, **changes):
        used = {d.values["product_id"] for d in details if d.values["order_id"] == str(for_order)}
        pid = pid or rng.choice([p for p in range(1, N_SELLABLE + 1) if str(p) not in used])
        values = {"order_detail_id": str(next_detail[0]), "order_id": str(for_order), "product_id": str(pid),
                  "quantity": "1", "unit_price": f"{price_of.get(pid, 1000.0):.2f}"}
        next_detail[0] += 1
        values.update(changes)
        return values

    # sacrificial orders (their own ids 1001+, each with one valid-looking line)
    later_customer = next(c for c in ordering_ids if reg_of[c] > date(2025, 6, 1))
    later_customer2 = next(c for c in reversed(ordering_ids) if reg_of[c] > date(2025, 6, 1))
    base = {"customer_id": str(ordering_ids[0]), "order_date": "2025-09-15", "order_status": "Completed"}
    plan = [
        ("invalid_date", "invalid_date", {"order_date": "2026-02-30"}),
        ("date_not_a_date", "invalid_date", {"order_date": "last tuesday"}),
        ("missing_date", "missing_value", {"order_date": ""}),
        ("future_date", "future_date", {"order_date": "2031-01-15"}),
        ("date_before_2015", "out_of_range", {"order_date": "2010-05-01"}),
        ("invalid_status", "invalid_value", {"order_status": "Delivered"}),
        ("missing_status", "missing_value", {"order_status": ""}),
        ("missing_customer_id", "missing_value", {"customer_id": ""}),
        ("customer_not_in_source", "fk_missing_parent", {"customer_id": "99999"}),
        ("customer_id_not_numeric", "invalid_integer", {"customer_id": "abc"}),
        ("customer_was_rejected", "fk_rejected_parent", {"customer_id": str(rejected_customer_id)}),
        ("order_before_registration", "business_rule",
         {"customer_id": str(later_customer), "order_date": (reg_of[later_customer] - timedelta(days=30)).isoformat()}),
        ("order_before_registration", "business_rule",
         {"customer_id": str(later_customer2), "order_date": (reg_of[later_customer2] - timedelta(days=10)).isoformat()}),
    ]
    for n, (fault, code, change) in enumerate(plan):
        oid = 1001 + n
        values = {"order_id": str(oid), **base, **change}
        orders.insert(rng.randint(0, len(orders)), Row(values, tag(fault, "reject", code)))
        details.insert(rng.randint(0, len(details)), Row(add_line(oid, quantity="2"),
                       tag("line_of_rejected_order", "reject", "fk_rejected_parent")))

    clean_orders = [o for o in base_orders]
    for original in rng.sample(clean_orders, 4):
        dup = original.copy(); dup.tag = tag("exact_duplicate", "reject", "duplicate_exact")
        insert_after(orders, original, dup, rng)
    for original in rng.sample(clean_orders[10:], 2):
        dup = original.copy(); dup.values["order_status"] = "Returned" if original.values["order_status"] != "Returned" else "Pending"
        dup.tag = tag("same_id_different_data", "reject", "duplicate_key")
        insert_after(orders, original, dup, rng)
    bad = base_orders[0].copy(); bad.values["order_id"] = "1100"
    orders.insert(rng.randint(1, len(orders)), Row(bad.values, tag("extra_field", "reject", "malformed_row"), malformed=True))

    # clean-but-messy orders
    candidates = [o for o in base_orders if o.tag is None and o.values["order_status"] in ("Completed", "Shipped", "Cancelled")]
    sample = rng.sample(candidates, 30)
    for row in sample[:15]:
        real = row.values["order_status"]
        row.values["order_status"] = rng.choice([f" {real.lower()}", real.upper(), f"{real.lower()} "])
        row.tag = tag("inconsistent_status_text", "clean", expected={"order_status": real})
    for row, style in zip(sample[15:], ["%d/%m/%Y", "%Y/%m/%d", "%b %d, %Y", "%d-%m-%Y", "%B %d, %Y"] * 3):
        d = date.fromisoformat(row.values["order_date"])
        row.tag = tag("date_format", "clean", expected={"order_date": d.isoformat()})
        row.values["order_date"] = d.strftime(style)

    # order line faults on healthy orders
    healthy = [o for o in base_orders if o.tag is None]
    def line_fault(fault, code, **change):
        order = rng.choice(healthy)
        pid = change.pop("pid", None)
        values = add_line(int(order.values["order_id"]), pid, **change)
        details.insert(rng.randint(0, len(details)), Row(values, tag(fault, "reject", code)))
    line_fault("negative_quantity", "out_of_range", quantity="-2")
    line_fault("negative_quantity", "out_of_range", quantity="-1")
    line_fault("zero_quantity", "out_of_range", quantity="0")
    line_fault("quantity_not_numeric", "invalid_integer", quantity="two")
    line_fault("quantity_not_whole", "invalid_integer", quantity="2.5")
    line_fault("quantity_too_large", "out_of_range", quantity="5000")
    line_fault("missing_quantity", "missing_value", quantity="")
    line_fault("negative_price", "out_of_range", unit_price="-250.00")
    line_fault("zero_price", "out_of_range", unit_price="0")
    line_fault("price_not_numeric", "invalid_number", unit_price="abc")
    line_fault("missing_price", "missing_value", unit_price="")
    line_fault("price_above_list", "business_rule", pid=1, unit_price=f"{price_of[1] * 1.5:.2f}")
    line_fault("product_not_in_source", "fk_missing_parent", pid=9999, unit_price="500.00")
    line_fault("product_was_rejected", "fk_rejected_parent", pid=38, unit_price="500.00")
    line_fault("missing_product_id", "missing_value", product_id="")
    line_fault("order_not_in_source", "fk_missing_parent", order_id="99999")
    for _ in range(2):
        order = rng.choice(healthy)
        line_fault("order_was_rejected", "fk_rejected_parent", order_id="1003")

    clean_lines = [d for d in base_details]
    for original in rng.sample(clean_lines, 3):
        dup = original.copy(); dup.tag = tag("exact_duplicate", "reject", "duplicate_exact")
        insert_after(details, original, dup, rng)
    for original in rng.sample(clean_lines, 2):
        dup = original.copy(); dup.values["quantity"] = "9"; dup.tag = tag("same_id_different_data", "reject", "duplicate_key")
        insert_after(details, original, dup, rng)
    for n, original in enumerate(rng.sample(clean_lines, 2)):
        dup = original.copy(); dup.values["order_detail_id"] = str(6001 + n)
        dup.tag = tag("same_order_and_product_new_id", "reject", "duplicate_order_product")
        insert_after(details, original, dup, rng)
    bad = base_details[0].copy(); bad.values["order_detail_id"] = "7001"
    details.insert(rng.randint(1, len(details)), Row(bad.values, tag("extra_field", "reject", "malformed_row"), malformed=True))

    # clean-but-messy lines
    messy = rng.sample([d for d in base_details if d.tag is None], 14)
    for row in messy[:7]:
        q = row.values["quantity"]; row.values["quantity"] = f"{q}.0"
        row.tag = tag("quantity_as_decimal_text", "clean", expected={"quantity": q})
    for row in messy[7:]:
        p = float(row.values["unit_price"])
        row.values["unit_price"] = rng.choice([f"LKR {p:,.2f}", f"Rs. {p:,.2f}"])
        row.tag = tag("price_with_currency_text", "clean", expected={"unit_price": f"{p:.2f}"})


def write_table(out_dir: Path, table: str, rows: list[Row], manifest: list[dict]) -> None:
    with (out_dir / FILES[table]).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADERS[table])
        for index, row in enumerate(rows):
            record = [row.values[c] for c in COLUMNS[table]]
            if row.malformed:
                record.append("UNEXPECTED_EXTRA_FIELD")
            writer.writerow(record)
            if row.tag:
                manifest.append({"table": table, "source_row": index + 2,
                                 "key": row.values[KEY[table]], **row.tag})


def generate(out_dir: Path, seed: int = SEED) -> dict:
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    customers, products, orders, details, ordering_ids, reg_of, price_of = build_clean(rng)
    pool_customers = [c for c in range(1, N_BASE_CUSTOMERS + 1) if c not in set(ordering_ids)]
    pool_products = list(range(N_SELLABLE + 1, len(PRODUCTS) + 1))

    inject_customers(rng, customers, ordering_ids, pool_customers)
    inject_products(rng, products, pool_products)
    rejected_customer = next(int(c.values["customer_id"]) for c in customers
                             if c.tag and c.tag["fault"] == "missing_email")
    inject_orders_and_details(rng, orders, details, price_of, reg_of, ordering_ids, rejected_customer)

    manifest: list[dict] = []
    for table, rows in (("customers", customers), ("products", products), ("orders", orders), ("order_details", details)):
        write_table(out_dir, table, rows, manifest)
    summary = {t: {"rows_in_file": len(r)} for t, r in
               (("customers", customers), ("products", products), ("orders", orders), ("order_details", details))}
    by_fault: dict[str, int] = {}
    for m in manifest:
        by_fault[f"{m['table']}.{m['fault']}"] = by_fault.get(f"{m['table']}.{m['fault']}", 0) + 1
    document = {"seed": seed, "rows": summary, "fault_counts": dict(sorted(by_fault.items())), "faults": manifest}
    (out_dir / "fault_manifest.json").write_text(json.dumps(document, indent=1), encoding="utf-8")
    return document


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent.parent / "data" / "raw")
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    result = generate(args.out, args.seed)
    print(f"Wrote raw files to {args.out}")
    for table, info in result["rows"].items():
        print(f"  {table}: {info['rows_in_file']} data rows")
    print(f"  injected faults: {len(result['faults'])}")
