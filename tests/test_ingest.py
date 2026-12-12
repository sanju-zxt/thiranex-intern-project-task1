"""Tests for :mod:`app.ingest` — CSV/Excel/DB import into canonical datasets.

Every test creates its own dataset through the public API and removes it again
via the ``created`` fixture, so the suite can run in any order.
"""

from __future__ import annotations

import io
import sqlite3
from datetime import date, timedelta

import pandas as pd
import pytest

from app import config, db, ingest
from app.ingest import IngestError
from app.models import ImportRequest


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _csv(*rows: str) -> bytes:
    """Join CSV lines into UTF-8 bytes."""
    return ("\n".join(rows) + "\n").encode("utf-8")


def _table_rows(dataset_id: str) -> list[dict]:
    """Read a dataset table straight out of SQLite, oldest order first."""
    table = ingest.table_name_for(dataset_id)
    with db.get_conn() as conn:
        return [
            dict(row)
            for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY order_date, order_id')
        ]


def _xlsx(sheets: dict[str, list[list]]) -> bytes:
    """Build a real .xlsx workbook in memory; each sheet is header + rows."""
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for sheet_name, rows in sheets.items():
            frame = pd.DataFrame(rows[1:], columns=rows[0])
            frame.to_excel(writer, sheet_name=sheet_name, index=False)
    return buffer.getvalue()


@pytest.fixture()
def created():
    """Track datasets made by a test and delete them afterwards."""
    ids: list[str] = []

    def track(meta):
        ids.append(meta.id)
        return meta

    yield track
    for dataset_id in ids:
        try:
            ingest.delete_dataset(dataset_id)
        except IngestError:
            pass


# ---------------------------------------------------------------------------
# CSV: aliases, derived columns, defaults
# ---------------------------------------------------------------------------


def test_csv_alias_mapping_derives_revenue_cost_and_profit(created):
    data = _csv(
        "Order Date,Quantity,Product Name,Unit Price,Discount %,Region,"
        "Category,Channel,Segment,Customer,Order ID",
        "2024-03-04,2,Aurora Laptop,1000,10%,North,Computers,Online,Consumer,Asha,N-1",
        "2024-03-05,1,Glide Mouse,500,0,South,Accessories,Retail,Business,Ravi,N-2",
    )
    meta = created(ingest.ingest_file(data, "aliased.csv", name="Aliased"))

    assert meta.row_count == 2
    assert meta.source == "csv"
    assert meta.currency == "INR"
    assert meta.date_min == "2024-03-04"
    assert meta.date_max == "2024-03-05"
    assert meta.columns == sorted(config.CANONICAL_COLUMNS)
    assert meta.created_at.endswith("Z")

    rows = _table_rows(meta.id)
    first = rows[0]
    assert first["product"] == "Aurora Laptop"
    assert first["quantity"] == 2
    assert first["unit_price"] == pytest.approx(1000.0)
    assert first["discount"] == pytest.approx(0.10)
    # revenue = quantity * unit_price * (1 - discount)
    assert first["revenue"] == pytest.approx(2 * 1000 * 0.9)
    assert first["cost"] == pytest.approx(1800 * 0.6)
    assert first["profit"] == pytest.approx(1800 - 1080)
    assert first["customer_name"] == "Asha"
    assert first["order_id"] == "N-1"
    assert rows[1]["category"] == "Accessories"
    assert rows[1]["profit"] == pytest.approx(500 * 0.4)


def test_revenue_from_sales_alias_backfills_unit_price(created):
    data = _csv(
        "date,item,units,sales",
        "2024-01-01,Gadget,4,800",
        "2024-01-02,Widget,2,100",
    )
    meta = created(ingest.ingest_file(data, "sales.csv"))
    rows = _table_rows(meta.id)

    # "sales" -> revenue, "units" -> quantity, "item" -> product, "date" -> order_date
    assert rows[0]["revenue"] == pytest.approx(800.0)
    assert rows[0]["quantity"] == 4
    # unit_price is reconstructed as revenue / quantity when it is absent
    assert rows[0]["unit_price"] == pytest.approx(200.0)
    assert rows[1]["unit_price"] == pytest.approx(50.0)
    # discount defaults to 0 and order ids are synthesised
    assert rows[0]["discount"] == 0
    assert [row["order_id"] for row in rows] == ["ROW-0001", "ROW-0002"]


def test_percent_discount_strings_and_numeric_percentages(created):
    data = _csv(
        "order date,product,quantity,unit price,discount",
        "2024-01-01,A,1,100,10%",
        "2024-01-02,B,1,100,25",
        "2024-01-03,C,1,100,0.5",
        "2024-01-04,D,1,100,5 %",
        "2024-01-05,E,1,100,",
    )
    meta = created(ingest.ingest_file(data, "discounts.csv"))
    discounts = [row["discount"] for row in _table_rows(meta.id)]

    assert discounts == pytest.approx([0.10, 0.25, 0.50, 0.05, 0.0])


def test_unknown_columns_are_dropped_with_warning(created, caplog):
    data = _csv(
        "order date,product,amount,notes,warehouse_code",
        "2024-01-01,A,100,ignore me,W-1",
    )
    with caplog.at_level("WARNING", logger="app.ingest"):
        meta = created(ingest.ingest_file(data, "extra.csv"))

    assert meta.row_count == 1
    assert "notes" in caplog.text and "warehouse_code" in caplog.text
    assert _table_rows(meta.id)[0]["revenue"] == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------


def test_dayfirst_fallback_parses_year_first_dmy_dates(created):
    data = _csv(
        "order date,product,amount",
        "2024-01-05,A,10",
        "2024-31-12,B,20",  # fails month-first, works with dayfirst
        "2024-13-04,C,30",
    )
    meta = created(ingest.ingest_file(data, "dayfirst.csv"))
    rows = _table_rows(meta.id)

    assert meta.date_min == "2024-01-05"
    assert meta.date_max == "2024-12-31"
    assert [row["order_date"] for row in rows] == ["2024-01-05", "2024-04-13", "2024-12-31"]


def test_invalid_date_rows_are_dropped_and_counted(created, caplog):
    data = _csv(
        "date,product,amount",
        "2024-01-01,Good,10",
        "not-a-date,Bad,20",
        ",No date,30",
        "2024-01-02,Good again,40",
    )
    with caplog.at_level("WARNING", logger="app.ingest"):
        meta = created(ingest.ingest_file(data, "baddates.csv"))

    assert meta.row_count == 2
    assert "dropped 2 of 4 rows" in caplog.text
    assert {row["product"] for row in _table_rows(meta.id)} == {"Good", "Good again"}


def test_negative_and_non_finite_revenue_rows_are_dropped(created):
    data = _csv(
        "date,product,amount",
        "2024-01-01,Keep,100",
        "2024-01-02,Negative,-100",
        "2024-01-03,Blank,",
        "2024-01-04,huge,inf",
    )
    meta = created(ingest.ingest_file(data, "revenue.csv"))
    rows = _table_rows(meta.id)

    assert meta.row_count == 1
    assert rows[0]["product"] == "Keep"
    assert rows[0]["revenue"] > 0


# ---------------------------------------------------------------------------
# Encoding / delimiters
# ---------------------------------------------------------------------------


def test_utf8_bom_and_semicolon_delimiter(created):
    text = (
        "\ufeffOrder Date;Product;Revenue;Quantity\n"
        "2024-02-01;BOM Product;250;2\n"
        "2024-02-02;Second;125;1\n"
    )
    meta = created(ingest.ingest_file(text.encode("utf-8"), "bom.csv"))
    rows = _table_rows(meta.id)

    assert meta.row_count == 2
    # The BOM must not survive into the header, otherwise order_date is lost.
    assert rows[0]["order_date"] == "2024-02-01"
    assert rows[0]["product"] == "BOM Product"
    assert rows[0]["revenue"] == pytest.approx(250.0)


def test_cp1252_encoded_file_is_decoded(created):
    text = "Order Date,Product,Revenue\n2024-01-01,Café item,10\n"
    meta = created(ingest.ingest_file(text.encode("cp1252"), "cp1252.csv"))

    assert meta.row_count == 1
    assert _table_rows(meta.id)[0]["product"] == "Café item"


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------


def test_xlsx_roundtrip_and_sheet_selection(created):
    data = _xlsx(
        {
            "Sheet1": [
                ["Order Date", "Product", "Revenue"],
                ["2024-01-01", "First sheet", 10],
            ],
            "Q2": [
                ["Order Date", "Product", "Revenue"],
                ["2024-04-01", "Q2 A", 100],
                ["2024-05-01", "Q2 B", 200],
            ],
        }
    )

    default = created(ingest.ingest_file(data, "book.xlsx", name="Default sheet"))
    assert default.source == "excel"
    assert default.row_count == 1
    assert _table_rows(default.id)[0]["product"] == "First sheet"

    second = created(ingest.ingest_file(data, "book.xlsx", name="Q2 sheet", sheet="Q2"))
    assert second.row_count == 2
    assert {row["product"] for row in _table_rows(second.id)} == {"Q2 A", "Q2 B"}

    with pytest.raises(IngestError) as excinfo:
        ingest.ingest_file(data, "book.xlsx", sheet="Nope")
    assert "Sheet1" in str(excinfo.value) and "Q2" in str(excinfo.value)


def test_excel_numeric_serial_dates(created):
    serials = [45305, 45306, 45307]  # days since 1899-12-30
    # Build the sheet explicitly so the date column is really numeric.
    buffer = io.BytesIO()
    frame = pd.DataFrame(
        {
            "Order Date": serials,
            "Product": ["A", "B", "C"],
            "Revenue": [10, 20, 30],
        }
    )
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        frame.to_excel(writer, sheet_name="Sheet1", index=False)
    data = buffer.getvalue()

    meta = created(ingest.ingest_file(data, "serials.xlsx"))
    rows = _table_rows(meta.id)
    expected = [(date(1899, 12, 30) + timedelta(days=s)).isoformat() for s in serials]

    assert [row["order_date"] for row in rows] == expected
    assert meta.date_min == expected[0]


# ---------------------------------------------------------------------------
# Database import
# ---------------------------------------------------------------------------


def _make_sqlite_source(path, rows: list[tuple]) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE sales (order_date TEXT, product TEXT, quantity INTEGER, revenue REAL)"
        )
        connection.executemany("INSERT INTO sales VALUES (?,?,?,?)", rows)
        connection.commit()
    finally:
        connection.close()


def test_sqlite_import_from_temp_file(created, tmp_path):
    source = tmp_path / "shop.db"
    _make_sqlite_source(
        source,
        [
            ("2024-01-01", "Imported A", 2, 200.0),
            ("2024-01-02", "Imported B", 1, 50.0),
        ],
    )
    request = ImportRequest(name="Local DB", kind="sqlite", connection=str(source), table="sales")
    meta = created(ingest.ingest_database(request))

    assert meta.source == "sqlite"
    assert meta.row_count == 2
    rows = _table_rows(meta.id)
    assert rows[0]["product"] == "Imported A"
    assert rows[0]["revenue"] == pytest.approx(200.0)
    # The existing order_id-less table still gets synthesised ids.
    assert rows[0]["order_id"].startswith("ROW-")


def test_sqlite_import_with_query_override(created, tmp_path):
    source = tmp_path / "shop.db"
    _make_sqlite_source(
        source,
        [
            ("2024-01-01", "North item", 1, 100.0),
            ("2024-01-02", "South item", 1, 200.0),
        ],
    )
    request = ImportRequest(
        name="Filtered DB",
        kind="sqlite",
        connection=str(source),
        table="sales",
        query="SELECT * FROM sales WHERE product LIKE 'North%'",
    )
    meta = created(ingest.ingest_database(request))

    assert meta.row_count == 1
    assert _table_rows(meta.id)[0]["product"] == "North item"


def test_sqlite_import_missing_file_raises():
    request = ImportRequest(
        name="Missing", kind="sqlite", connection="C:/nope/does-not-exist.db", table="sales"
    )
    with pytest.raises(IngestError) as excinfo:
        ingest.ingest_database(request)
    assert "not found" in str(excinfo.value).lower()


def test_database_import_rejects_unsafe_identifiers():
    request = ImportRequest(
        name="Injection", kind="sqlite", connection="anything.db", table="sales; DROP TABLE x"
    )
    with pytest.raises(IngestError) as excinfo:
        ingest.ingest_database(request)
    assert "Invalid table name" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Metadata, preview, filters, delete
# ---------------------------------------------------------------------------


def test_duplicate_names_get_distinct_ids_and_both_persist(created):
    data = _csv("date,product,amount", "2024-01-01,Same,10")
    first = created(ingest.ingest_file(data, "one.csv", name="Same name"))
    second = created(ingest.ingest_file(data, "two.csv", name="Same name"))

    assert first.id != second.id
    assert ingest.table_name_for(first.id) != ingest.table_name_for(second.id)
    listed = {meta.id for meta in ingest.list_datasets()}
    assert {first.id, second.id} <= listed
    assert ingest.get_dataset(second.id).name == "Same name"


def test_list_datasets_is_newest_first(created):
    older = created(ingest.ingest_file(_csv("date,product,amount", "2024-01-01,A,1"), "a.csv"))
    newer = created(ingest.ingest_file(_csv("date,product,amount", "2024-01-02,B,2"), "b.csv"))

    ids = [meta.id for meta in ingest.list_datasets()]
    assert ids.index(newer.id) < ids.index(older.id)


def test_preview_returns_latest_rows_and_filters(created):
    data = _csv(
        "order date,product,category,region,channel,segment,quantity,revenue",
        "2024-01-01,Zeta,Audio,North,Online,Consumer,1,100",
        "2024-02-01,Alpha,Audio,South,Retail,Consumer,2,200",
        "2024-03-01,Mid,Video,North,Online,Business,3,300",
        "2024-04-01,Alpha,Audio,West,Partner,Business,1,400",
    )
    meta = created(ingest.ingest_file(data, "preview.csv"))

    preview = ingest.preview_dataset(meta.id, limit=2)
    assert preview.columns == list(config.TABLE_COLUMNS)
    assert preview.row_count == 4
    assert len(preview.rows) == 2
    dates = [row[0] for row in preview.rows]
    assert dates == ["2024-04-01", "2024-03-01"]  # newest first
    assert preview.rows[0][2] == "Alpha"
    assert len(preview.rows[0]) == len(config.TABLE_COLUMNS)

    # limit is clamped to at least one row
    assert len(ingest.preview_dataset(meta.id, limit=0).rows) == 1
    assert len(ingest.preview_dataset(meta.id, limit=25).rows) == 4

    options = ingest.filter_options(meta.id)
    assert options.date_min == "2024-01-01"
    assert options.date_max == "2024-04-01"
    assert options.products == ["Alpha", "Mid", "Zeta"]  # sorted, de-duplicated
    assert options.regions == ["North", "South", "West"]
    assert options.categories == ["Audio", "Video"]
    assert options.channels == ["Online", "Partner", "Retail"]
    assert options.segments == ["Business", "Consumer"]


def test_blank_dimension_values_are_not_offered_as_filters(created):
    data = _csv(
        "date,product,amount,region",
        "2024-01-01,A,10,North",
        "2024-01-02,B,20,",
        "2024-01-03,C,30,   ",
    )
    meta = created(ingest.ingest_file(data, "blank.csv"))
    options = ingest.filter_options(meta.id)

    assert options.regions == ["North", "Unspecified"]
    assert "" not in options.regions
    assert "   " not in options.regions


def test_delete_dataset_drops_table_and_metadata(created):
    meta = created(ingest.ingest_file(_csv("date,product,amount", "2024-01-01,A,10"), "del.csv"))
    table = ingest.table_name_for(meta.id)

    ingest.delete_dataset(meta.id)

    with pytest.raises(IngestError):
        ingest.get_dataset(meta.id)
    with db.get_conn() as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
    assert exists is None
    assert meta.id not in {dataset.id for dataset in ingest.list_datasets()}


def test_unknown_dataset_errors_everywhere():
    unknown = "deadbeef"
    for call in (
        lambda: ingest.get_dataset(unknown),
        lambda: ingest.table_name_for(unknown),
        lambda: ingest.preview_dataset(unknown),
        lambda: ingest.filter_options(unknown),
        lambda: ingest.delete_dataset(unknown),
    ):
        with pytest.raises(IngestError) as excinfo:
            call()
        assert unknown in str(excinfo.value)


def test_dataset_table_has_date_and_product_indexes(created):
    meta = created(ingest.ingest_file(_csv("date,product,amount", "2024-01-01,A,10"), "ix.csv"))
    table = ingest.table_name_for(meta.id)

    with db.get_conn() as conn:
        names = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = ?", (table,)
            )
        }
    assert f"ix_{table}_date" in names
    assert f"ix_{table}_product" in names


# ---------------------------------------------------------------------------
# Rejections
# ---------------------------------------------------------------------------


def test_missing_product_column_raises_actionable_error():
    data = _csv("order date,amount,region", "2024-01-01,100,North")
    with pytest.raises(IngestError) as excinfo:
        ingest.ingest_file(data, "no-product.csv")
    message = str(excinfo.value)
    assert "product column" in message
    assert "Product" in message


def test_missing_revenue_and_price_raises():
    data = _csv("order date,product,quantity", "2024-01-01,A,2")
    with pytest.raises(IngestError) as excinfo:
        ingest.ingest_file(data, "no-revenue.csv")
    assert "revenue" in str(excinfo.value).lower()


def test_header_only_file_raises():
    with pytest.raises(IngestError) as excinfo:
        ingest.ingest_file(_csv("order date,product,amount"), "empty.csv")
    assert "no data rows" in str(excinfo.value).lower()


def test_all_rows_rejected_raises_with_reason():
    data = _csv(
        "date,product,amount",
        "bad,Broken,10",
        "worse,Also broken,20",
    )
    with pytest.raises(IngestError) as excinfo:
        ingest.ingest_file(data, "all-bad.csv")
    message = str(excinfo.value).lower()
    assert "no usable rows" in message
    assert "unreadable dates" in message


def test_unsupported_extension_raises():
    with pytest.raises(IngestError) as excinfo:
        ingest.ingest_file(b"whatever", "report.pdf")
    assert ".csv" in str(excinfo.value)


def test_invalid_dataset_id_is_rejected():
    with pytest.raises(IngestError):
        ingest.table_name_for("../etc/passwd")


# ---------------------------------------------------------------------------
# Demo dataset
# ---------------------------------------------------------------------------


def test_demo_dataset_is_loaded_once_and_reused(created):
    sample = config.SAMPLE_CSV
    sample.parent.mkdir(parents=True, exist_ok=True)
    sample.write_text(
        "order_date,product,category,region,channel,quantity,unit_price,discount\n"
        "2024-04-01,Demo Laptop,Computers,North,Online,1,62000,0.05\n"
        "2024-04-02,Demo Mouse,Accessories,South,Retail,2,1500,0\n",
        encoding="utf-8",
    )
    try:
        # Another test may already have loaded the bundled demo dataset.
        for meta in ingest.list_datasets():
            if meta.source == "demo":
                ingest.delete_dataset(meta.id)
        first = created(ingest.load_demo_dataset())
        second = ingest.load_demo_dataset()

        assert first.id == second.id  # idempotent: no duplicate demo dataset
        assert first.source == "demo"
        assert first.name == "Demo — 2024–25 Retail Sales"
        assert first.row_count == 2
        assert first.currency == "INR"
        demo_ids = [meta.id for meta in ingest.list_datasets() if meta.source == "demo"]
        assert demo_ids == [first.id]
    finally:
        if sample.exists():
            sample.unlink()
