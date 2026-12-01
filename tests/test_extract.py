import pytest

from conftest import write_csv
from src.extract import ExtractionError, extract_all, read_csv_file
from src.transform import standardise_column_name

CUSTOMER_HEADER = ["Customer ID", "First Name", "Last Name", "Email", "City", "Registration Date"]


@pytest.mark.parametrize("raw, expected", [
    ("Customer ID", "customer_id"), (" First Name ", "first_name"), ("EMAIL", "email"),
    ("unit-price", "unit_price"), ("\ufeffOrder ID", "order_id"), ("Stock  Quantity", "stock_quantity"),
])
def test_column_names_are_standardised(raw, expected):
    assert standardise_column_name(raw) == expected


def test_reads_rows_standardises_headers_and_keeps_line_numbers(tmp_path):
    path = write_csv(tmp_path / "c.csv", CUSTOMER_HEADER, [["1", "A", "B", "a@b.com", "X", "2025-01-01"],
                                                           ["2", "C", "D", "c@d.com", "Y", "2025-01-02"]])
    result = read_csv_file(path, "customers")
    assert list(result.data.columns) == ["customer_id", "first_name", "last_name", "email", "city",
                                         "registration_date", "source_row"]
    assert result.data["source_row"].tolist() == [2, 3]
    assert result.data.loc[0, "customer_id"] == "1"          # values stay strings
    assert result.original_columns == CUSTOMER_HEADER


def test_missing_file_raises(tmp_path):
    with pytest.raises(ExtractionError, match="not found"):
        read_csv_file(tmp_path / "nope.csv", "customers")


def test_zero_byte_file_raises(tmp_path):
    path = tmp_path / "empty.csv"
    path.write_text("")
    with pytest.raises(ExtractionError, match="empty"):
        read_csv_file(path, "customers")


def test_header_only_file_returns_no_rows_with_warning(tmp_path):
    result = read_csv_file(write_csv(tmp_path / "h.csv", CUSTOMER_HEADER, []), "customers")
    assert result.data.empty
    assert any("no data rows" in w for w in result.warnings)


def test_missing_required_column_raises_and_names_it(tmp_path):
    path = write_csv(tmp_path / "c.csv", ["Customer ID", "First Name"], [["1", "A"]])
    with pytest.raises(ExtractionError, match="email"):
        read_csv_file(path, "customers")


def test_duplicate_header_names_raise(tmp_path):
    path = write_csv(tmp_path / "c.csv", ["id", "ID", "x"], [["1", "2", "3"]])
    with pytest.raises(ExtractionError, match="duplicate column"):
        read_csv_file(path, "customers", expected_columns=["id"])


def test_extra_columns_are_ignored_with_warning(tmp_path):
    path = write_csv(tmp_path / "c.csv", CUSTOMER_HEADER + ["Notes"], [["1", "A", "B", "a@b.com", "X", "2025-01-01", "hi"]])
    result = read_csv_file(path, "customers")
    assert "notes" not in result.data.columns
    assert any("notes" in w for w in result.warnings)


def test_malformed_rows_are_collected_not_dropped_silently(tmp_path):
    path = write_csv(tmp_path / "c.csv", CUSTOMER_HEADER, [
        ["1", "A", "B", "a@b.com", "X", "2025-01-01"],
        ["2", "C", "D", "c@d.com", "Y", "2025-01-02", "EXTRA"],     # line 3: too many fields
        ["3", "E", "F"],                                            # line 4: too few fields
        ["4", "G", "H", "g@h.com", "Z", "2025-01-04"]])
    result = read_csv_file(path, "customers")
    assert result.data["customer_id"].tolist() == ["1", "4"]
    assert result.data["source_row"].tolist() == [2, 5]             # line numbers survive the skipped rows
    assert [(m.line_number, m.field_count) for m in result.malformed] == [(3, 7), (4, 3)]
    assert result.malformed[0].expected_fields == 6


def test_blank_lines_are_skipped_and_counted(tmp_path):
    path = tmp_path / "c.csv"
    path.write_text(",".join(CUSTOMER_HEADER) + "\n1,A,B,a@b.com,X,2025-01-01\n\n\n2,C,D,c@d.com,Y,2025-01-02\n")
    result = read_csv_file(path, "customers")
    assert result.data["source_row"].tolist() == [2, 5]
    assert result.blank_lines == 2


def test_utf8_bom_is_handled(tmp_path):
    path = tmp_path / "c.csv"
    path.write_bytes(b"\xef\xbb\xbf" + ",".join(CUSTOMER_HEADER).encode() + b"\n1,A,B,a@b.com,X,2025-01-01\n")
    assert read_csv_file(path, "customers").data.loc[0, "customer_id"] == "1"


def test_invalid_utf8_raises(tmp_path):
    path = tmp_path / "c.csv"
    path.write_bytes(",".join(CUSTOMER_HEADER).encode() + b"\n1,Caf\xe9,B,a@b.com,X,2025-01-01\n")
    with pytest.raises(ExtractionError, match="UTF-8"):
        read_csv_file(path, "customers")


def test_quoted_commas_and_values_are_kept_intact(tmp_path):
    path = write_csv(tmp_path / "c.csv", CUSTOMER_HEADER, [["1", "A", "B", "a@b.com", "Colombo, Western", "2025-01-01"]])
    assert read_csv_file(path, "customers").data.loc[0, "city"] == "Colombo, Western"


def test_extract_all_reads_the_four_generated_files(generated):
    raw_dir, _ = generated
    results = extract_all(raw_dir)
    assert set(results) == {"customers", "products", "orders", "order_details"}
    assert all(len(r.malformed) == 1 for r in results.values())      # one injected bad line per file


def test_extract_all_fails_if_any_file_is_missing(generated, tmp_path):
    raw_dir, _ = generated
    for f in raw_dir.glob("*_raw.csv"):
        if f.name != "orders_raw.csv":
            (tmp_path / f.name).write_bytes(f.read_bytes())
    with pytest.raises(ExtractionError, match="orders"):
        extract_all(tmp_path)
