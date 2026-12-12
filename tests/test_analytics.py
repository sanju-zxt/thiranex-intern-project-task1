"""Tests for app.analytics."""

from __future__ import annotations

import math
from datetime import date, timedelta

import pytest

from app.analytics import export_rows, query_dataset
from app.models import QueryRequest, QueryResponse


def _total_revenue(rows: list[dict], **filters) -> float:
    def ok(r: dict) -> bool:
        if filters.get("date_from") and r["order_date"] < filters["date_from"]:
            return False
        if filters.get("date_to") and r["order_date"] > filters["date_to"]:
            return False
        if filters.get("category") and r["category"] != filters["category"]:
            return False
        if filters.get("search"):
            s = filters["search"].lower()
            if s not in r["product"].lower() and s not in r.get("customer_name", "").lower():
                return False
        return True

    return round(sum(r["revenue"] for r in rows if ok(r)), 2)


def test_query_payload_validates_and_basic_kpis(seeded_dataset, seed_rows):
    payload = query_dataset(seeded_dataset["id"], QueryRequest())
    parsed = QueryResponse.model_validate(payload)

    assert parsed.row_count == len(seed_rows)
    assert parsed.kpis.revenue == _total_revenue(seed_rows)
    assert parsed.kpis.units == sum(r["quantity"] for r in seed_rows)
    assert parsed.kpis.profit == round(sum(r["profit"] for r in seed_rows), 2)
    # orders = distinct order_id
    assert parsed.kpis.orders == len({r["order_id"] for r in seed_rows})
    assert parsed.kpis.customers == len({r["customer_id"] for r in seed_rows})
    assert parsed.kpis.aov == round(parsed.kpis.revenue / parsed.kpis.orders, 2)
    # discount_rate is revenue-weighted
    total_rev = sum(r["revenue"] for r in seed_rows)
    weighted_disc = sum(r["discount"] * r["revenue"] for r in seed_rows) / total_rev
    assert math.isclose(parsed.kpis.discount_rate, round(weighted_disc, 4), abs_tol=1e-4)


def test_date_filter_narrows_row_count(seeded_dataset, seed_rows):
    payload = query_dataset(
        seeded_dataset["id"],
        QueryRequest(date_from="2024-06-01", date_to="2024-06-30"),
    )
    QueryResponse.model_validate(payload)
    expected = [r for r in seed_rows if "2024-06-01" <= r["order_date"] <= "2024-06-30"]
    assert payload["row_count"] == len(expected)
    assert payload["kpis"]["revenue"] == _total_revenue(seed_rows, date_from="2024-06-01", date_to="2024-06-30")
    # filters echo
    assert payload["filters"]["date_from"] == "2024-06-01"
    assert payload["filters"]["date_to"] == "2024-06-30"


def test_category_filter_sums_only_that_category(seeded_dataset, seed_rows):
    payload = query_dataset(seeded_dataset["id"], QueryRequest(categories=["Audio"]))
    QueryResponse.model_validate(payload)
    expected = [r for r in seed_rows if r["category"] == "Audio"]
    assert payload["row_count"] == len(expected)
    assert payload["kpis"]["revenue"] == round(sum(r["revenue"] for r in expected), 2)
    # categories breakdown should contain Audio and be consistent
    labels = [c["label"] for c in payload["categories"]]
    assert labels == ["Audio"]


def test_search_matches_product_substring(seeded_dataset, seed_rows):
    payload = query_dataset(seeded_dataset["id"], QueryRequest(search="laptop"))
    QueryResponse.model_validate(payload)
    expected = [r for r in seed_rows if "laptop" in r["product"].lower()]
    assert payload["row_count"] == len(expected)
    assert payload["row_count"] > 0
    # case-insensitive also for customer name
    payload2 = query_dataset(seeded_dataset["id"], QueryRequest(search="CUSTOMER 001"))
    QueryResponse.model_validate(payload2)
    expected2 = [r for r in seed_rows if "customer 001" in r["customer_name"].lower()]
    assert payload2["row_count"] == len(expected2)
    assert payload2["row_count"] > 0


def test_trend_sums_to_total_and_sorted_no_duplicates(seeded_dataset, seed_rows):
    payload = query_dataset(seeded_dataset["id"], QueryRequest(granularity="month"))
    QueryResponse.model_validate(payload)
    trend = payload["trend"]
    periods = [p["period"] for p in trend]
    assert periods == sorted(periods)
    assert len(periods) == len(set(periods))
    # Sums match totals (within rounding).
    assert round(sum(p["revenue"] for p in trend), 2) == round(sum(r["revenue"] for r in seed_rows), 2)
    assert sum(p["orders"] for p in trend) >= 0
    assert round(sum(p["profit"] for p in trend), 2) == round(sum(r["profit"] for r in seed_rows), 2)


def test_granularity_switch_produces_iso_labels(seeded_dataset):
    month = query_dataset(seeded_dataset["id"], QueryRequest(granularity="month"))
    quarter = query_dataset(seeded_dataset["id"], QueryRequest(granularity="quarter"))
    year = query_dataset(seeded_dataset["id"], QueryRequest(granularity="year"))
    day = query_dataset(
        seeded_dataset["id"],
        QueryRequest(date_from="2024-01-01", date_to="2024-01-15", granularity="day"),
    )
    week = query_dataset(
        seeded_dataset["id"],
        QueryRequest(date_from="2024-01-01", date_to="2024-03-31", granularity="week"),
    )
    QueryResponse.model_validate(month)
    QueryResponse.model_validate(quarter)
    QueryResponse.model_validate(year)

    assert all(len(p["period"]) == 7 and p["period"][4] == "-" for p in month["trend"])  # YYYY-MM
    assert all("-Q" in p["period"] for p in quarter["trend"])
    assert all(len(p["period"]) == 4 for p in year["trend"])
    assert all(len(p["period"]) == 10 for p in day["trend"])  # YYYY-MM-DD
    assert all(len(p["period"]) == 10 for p in week["trend"])  # Monday date
    # month trend should cover full range with no gaps: 24 months for 2024-2025
    assert len(month["trend"]) == 24
    assert month["trend"][0]["period"] == "2024-01"
    assert month["trend"][-1]["period"] == "2025-12"


def test_top_products_limited_and_shares(seeded_dataset):
    payload = query_dataset(seeded_dataset["id"], QueryRequest())
    QueryResponse.model_validate(payload)
    top = payload["top_products"]
    assert 1 <= len(top) <= 10
    # sorted by revenue desc
    revenues = [p["revenue"] for p in top]
    assert revenues == sorted(revenues, reverse=True)
    assert all(0 <= p["share"] <= 1 for p in top)
    # shares are fractions of total revenue
    total = payload["kpis"]["revenue"]
    if total > 0:
        assert math.isclose(top[0]["share"], round(top[0]["revenue"] / total, 4), abs_tol=1e-4)
    # no more than 10
    assert len(top) <= 10
def test_weekday_has_7_rows_mon_to_sun(seeded_dataset):
    payload = query_dataset(seeded_dataset["id"], QueryRequest())
    QueryResponse.model_validate(payload)
    weekday = payload["weekday"]
    assert [w["label"] for w in weekday] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    assert len(weekday) == 7
    # totals match revenue
    assert round(sum(w["revenue"] for w in weekday), 2) == payload["kpis"]["revenue"]


def test_pareto_cumulative_ends_near_one(seeded_dataset):
    payload = query_dataset(seeded_dataset["id"], QueryRequest())
    QueryResponse.model_validate(payload)
    pareto = payload["pareto"]
    assert len(pareto) <= 15
    assert pareto == sorted(pareto, key=lambda r: (-r["revenue"], r["product"]))
    # cumulative increases
    cums = [p["cumulative_pct"] for p in pareto]
    assert cums == sorted(cums)
    # Since fixture has only 6 products total, top 15 covers all => cumulative ends at 1.0
    assert math.isclose(pareto[-1]["cumulative_pct"], 1.0, abs_tol=0.01)
    assert all(0 <= p["cumulative_pct"] <= 1.0001 for p in pareto)


def test_heatmap_indices_inside_bounds(seeded_dataset):
    payload = query_dataset(seeded_dataset["id"], QueryRequest(granularity="month"))
    QueryResponse.model_validate(payload)
    heatmap = payload["heatmap"]
    x = heatmap["x"]
    y = heatmap["y"]
    data = heatmap["data"]
    assert len(x) <= 12
    assert len(y) <= 8
    # dense: every x*y cell present
    assert len(data) == len(x) * len(y)
    for point in data:
        xi, yi, val = point
        assert 0 <= xi < len(x)
        assert 0 <= yi < len(y)
        assert isinstance(val, (int, float))
        assert val >= 0


def test_margin_equals_profit_over_revenue(seeded_dataset):
    payload = query_dataset(seeded_dataset["id"], QueryRequest())
    QueryResponse.model_validate(payload)
    k = payload["kpis"]
    expected = round(k["profit"] / k["revenue"], 4)
    assert math.isclose(k["margin"], expected, abs_tol=1e-4)
    # top product margins consistent
    for p in payload["top_products"]:
        if p["revenue"] == 0:
            assert p["margin"] == 0.0
        else:
            assert math.isclose(p["margin"], round(p["profit"] / p["revenue"], 4), abs_tol=1e-4)


def test_deltas_none_or_finite_and_margin_is_points(seeded_dataset):
    # A window whose previous window has no data => deltas None
    first = query_dataset(
        seeded_dataset["id"],
        QueryRequest(date_from="2024-01-01", date_to="2024-01-31"),
    )
    QueryResponse.model_validate(first)
    deltas = first["kpis"]["deltas"]
    # Previous window (Dec 2023) is outside the dataset -> previous empty => None
    for key in ["revenue", "orders", "units", "aov", "profit", "margin"]:
        assert deltas[key] is None

    # A later window should have finite deltas
    later = query_dataset(
        seeded_dataset["id"],
        QueryRequest(date_from="2024-03-01", date_to="2024-03-31"),
    )
    QueryResponse.model_validate(later)
    d2 = later["kpis"]["deltas"]
    # revenue/orders should be finite numbers (percent changes)
    assert isinstance(d2["revenue"], float)
    assert math.isfinite(d2["revenue"])
    assert isinstance(d2["margin"], float)
    assert math.isfinite(d2["margin"])

    # Margin delta is in percentage points: (current_margin - prev_margin) * 100
    # compute manually
    current = later["kpis"]
    # prev window is same length (31 days) ending 2024-02-29
    prev = query_dataset(
        seeded_dataset["id"],
        QueryRequest(date_from="2024-01-30", date_to="2024-02-29"),
    )
    # recompute expected margin delta for the later window relative to its own previous window
    # later window: 2024-03-01..2024-03-31 (31 days) -> prev is 2024-01-30..2024-02-29
    prev_k = prev["kpis"]
    expected_margin_pp = round((current["margin"] - prev_k["margin"]) * 100.0, 2)
    assert math.isclose(d2["margin"], expected_margin_pp, abs_tol=0.02)


def test_table_has_200_rows_and_total_matches_row_count(seeded_dataset, seed_rows):
    payload = query_dataset(seeded_dataset["id"], QueryRequest())
    QueryResponse.model_validate(payload)
    table = payload["table"]
    assert table["columns"] == [
        "order_date",
        "order_id",
        "product",
        "category",
        "region",
        "channel",
        "quantity",
        "revenue",
        "profit",
    ]
    assert len(table["rows"]) == 200
    assert table["total"] == payload["row_count"] == len(seed_rows)
    # ordered by order_date desc
    dates = [row[0] for row in table["rows"]]
    assert dates == sorted(dates, reverse=True)
    # all rows have the right width
    assert all(len(r) == len(table["columns"]) for r in table["rows"])


def test_unknown_dataset_raises(seeded_dataset):
    with pytest.raises(Exception) as exc:
        query_dataset("nope9999", QueryRequest())
    # Should be an IngestError (ValueError subclass in fallback)
    assert "Unknown dataset" in str(exc.value)


def test_export_rows_returns_columns_and_limit(seeded_dataset, seed_rows):
    cols, rows = export_rows(seeded_dataset["id"], QueryRequest())
    assert cols == [
        "order_date",
        "order_id",
        "product",
        "category",
        "region",
        "channel",
        "quantity",
        "revenue",
        "profit",
    ]
    assert len(rows) == len(seed_rows)  # fixture is < 100000
    assert len(rows) <= 100000
    # sorted desc by date
    dates = [r[0] for r in rows]
    assert dates == sorted(dates, reverse=True)
    # filter narrows export
    cols2, rows2 = export_rows(seeded_dataset["id"], QueryRequest(categories=["Audio"]))
    assert cols2 == cols
    expected = [r for r in seed_rows if r["category"] == "Audio"]
    assert len(rows2) == len(expected)
