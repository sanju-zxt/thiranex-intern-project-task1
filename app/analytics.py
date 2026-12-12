"""Analytics layer: query/filter/aggregate a dataset for the dashboard."""

from __future__ import annotations

import math
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from .config import TABLE_COLUMNS, TABLE_ROWS
from .db import get_conn
from .models import QueryRequest, QueryResponse

try:
    from .ingest import IngestError  # type: ignore[attr-defined]
except Exception:  # pragma: no cover - ingest may not exist yet
    class IngestError(ValueError):
        """Unknown dataset / ingest error (fallback when ingest.py is absent)."""


_WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_MAX_TREND_POINTS = 730
_TOP_PRODUCTS = 10
_PARETO_PRODUCTS = 15
_HEATMAP_CATEGORIES = 8
_HEATMAP_PERIODS = 12
_BREAKDOWN_CAP = 25
_EXPORT_LIMIT = 100_000


def _is_bad_number(value: Any) -> bool:
    """Return True for NaN/inf values that must never reach JSON."""
    return isinstance(value, (float, np.floating)) and (math.isnan(float(value)) or math.isinf(float(value)))


def _clean_number(value: Any, *, decimals: int | None = None, default: float = 0.0) -> float:
    """Convert numpy/scalar numbers to JSON-safe rounded floats."""
    if value is None or (isinstance(value, str) and value == ""):
        return default
    try:
        num = float(value)
    except Exception:
        return default
    if math.isnan(num) or math.isinf(num):
        return default
    if decimals is not None:
        num = round(num, decimals)
        # Avoid -0.0
        if num == 0.0:
            num = 0.0
    return num


def _clean_int(value: Any) -> int:
    """Convert numpy/scalar counts to JSON-safe ints."""
    if value is None or (isinstance(value, str) and value == ""):
        return 0
    try:
        num = float(value)
    except Exception:
        return 0
    if math.isnan(num) or math.isinf(num):
        return 0
    return int(round(num))


def _json_safe(value: Any) -> Any:
    """Recursively coerce values into JSON-safe Python primitives."""
    if value is None:
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        num = float(value)
        if math.isnan(num) or math.isinf(num):
            return None
        return num
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return value.isoformat()[:10] if not isinstance(value, datetime) else value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (np.ndarray,)):
        return [_json_safe(v) for v in value.tolist()]
    # pandas NA / NaT
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    return value


def _parse_date(value: str | None) -> date | None:
    """Parse a YYYY-MM-DD date string."""
    if not value:
        return None
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except Exception as exc:
        raise ValueError(f"invalid date {value!r}, expected YYYY-MM-DD") from exc


def _iso(d: date) -> str:
    return d.isoformat()


def _resolve_dataset(dataset_id: str) -> dict[str, Any]:
    """Load dataset metadata from SQLite. Raises IngestError when unknown."""
    if not dataset_id or not str(dataset_id).replace("-", "").replace("_", "").isalnum():
        # still try lookup; but block obviously unsafe ids
        pass
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, name, table_name, row_count, date_min, date_max, currency, source, columns_json "
            "FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
    if row is None:
        raise IngestError(f"Unknown dataset: {dataset_id!r}")
    meta = dict(row)
    # Safety: only allow ds_<hex-ish> table names.
    table_name = str(meta.get("table_name", ""))
    if not table_name.startswith("ds_") or not table_name.replace("_", "").isalnum():
        raise ValueError(f"unsafe table name stored for dataset {dataset_id!r}")
    return meta


def _escape_like(value: str) -> str:
    """Escape %, _ and backslash for SQL LIKE ... ESCAPE '\\'."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_where(
    meta: dict[str, Any],
    req: QueryRequest,
    *,
    date_from: date | None,
    date_to: date | None,
) -> tuple[str, list[Any]]:
    """Build a parameterised WHERE clause for the dataset table."""
    clauses: list[str] = []
    params: list[Any] = []

    if date_from is not None:
        clauses.append("order_date >= ?")
        params.append(_iso(date_from))
    if date_to is not None:
        clauses.append("order_date <= ?")
        params.append(_iso(date_to))

    def _in_clause(column: str, values: list[str]) -> None:
        cleaned = [str(v) for v in values if str(v).strip()]
        if not cleaned:
            return
        placeholders = ", ".join("?" for _ in cleaned)
        clauses.append(f'"{column}" IN ({placeholders})')
        params.extend(cleaned)

    _in_clause("region", req.regions)
    _in_clause("category", req.categories)
    _in_clause("channel", req.channels)
    _in_clause("segment", req.segments)
    _in_clause("product", req.products)

    search = (req.search or "").strip()
    if search:
        like = f"%{_escape_like(search.lower())}%"
        clauses.append("(LOWER(product) LIKE ? ESCAPE '\\' OR LOWER(COALESCE(customer_name, '')) LIKE ? ESCAPE '\\')")
        params.extend([like, like])

    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    return where, params


def _safe_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()
    return {str(r["name"]) for r in rows}


def _read_df(meta: dict[str, Any], where: str, params: list[Any], *, columns: list[str] | None = None) -> pd.DataFrame:
    """Read filtered rows into a pandas DataFrame."""
    table = meta["table_name"]
    with get_conn() as conn:
        available = _safe_columns(conn, table)
        if columns is None:
            wanted = [c for c in [
                "order_date", "order_id", "customer_id", "customer_name", "product",
                "category", "region", "channel", "segment", "quantity", "unit_price",
                "discount", "revenue", "cost", "profit",
            ] if c in available]
        else:
            wanted = [c for c in columns if c in available]
        if not wanted:
            wanted = ["rowid"]
        col_sql = ", ".join(f'"{c}"' for c in wanted)
        sql = f'SELECT {col_sql} FROM "{table}"{where}'
        rows = conn.execute(sql, params).fetchall()
        data = [dict(r) for r in rows]

    df = pd.DataFrame(data)
    if df.empty:
        # Ensure expected columns exist for downstream logic.
        for col in (columns or [
            "order_date", "order_id", "customer_id", "customer_name", "product",
            "category", "region", "channel", "segment", "quantity", "unit_price",
            "discount", "revenue", "cost", "profit",
        ]):
            if col not in df.columns:
                df[col] = pd.Series(dtype="object")
        return df

    # Coerce types.
    if "order_date" in df.columns:
        df["order_date"] = pd.to_datetime(df["order_date"], errors="coerce")
    for col in ("revenue", "profit", "cost", "unit_price", "discount"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    if "quantity" in df.columns:
        df["quantity"] = pd.to_numeric(df["quantity"], errors="coerce").fillna(0).astype(int)
    else:
        df["quantity"] = 1
    for col in ("product", "category", "region", "channel", "segment", "customer_name", "customer_id", "order_id"):
        if col in df.columns:
            df[col] = df[col].fillna("").astype(str)
    return df


def _add_derived(df: pd.DataFrame, granularity: str) -> pd.DataFrame:
    """Add month/period/weekday derived columns."""
    if df.empty:
        df = df.copy()
        df["month"] = pd.Series(dtype="object")
        df["period"] = pd.Series(dtype="object")
        df["weekday"] = pd.Series(dtype="object")
        return df

    out = df.copy()
    dt = pd.to_datetime(out["order_date"], errors="coerce")
    out["_dt"] = dt
    out["month"] = dt.dt.strftime("%Y-%m")
    out["weekday"] = dt.dt.day_name().str[:3]
    out["period"] = _period_series(dt, granularity)
    return out


def _period_series(dt: pd.Series, granularity: str) -> pd.Series:
    """Return ISO-ish period labels for a datetime series."""
    if granularity == "day":
        return dt.dt.strftime("%Y-%m-%d")
    if granularity == "week":
        # Monday start, label as that Monday's date.
        monday = dt - pd.to_timedelta(dt.dt.day_of_week % 7, unit="D")
        return monday.dt.strftime("%Y-%m-%d")
    if granularity == "month":
        return dt.dt.strftime("%Y-%m")
    if granularity == "quarter":
        q = dt.dt.quarter
        y = dt.dt.year
        return y.astype("Int64").astype(str) + "-Q" + q.astype("Int64").astype(str)
    if granularity == "year":
        return dt.dt.year.astype("Int64").astype(str)
    # Fallback: month
    return dt.dt.strftime("%Y-%m")


def _period_start(d: date, granularity: str) -> date:
    """Floor a date to the start of its period."""
    if granularity == "day":
        return d
    if granularity == "week":
        return d - timedelta(days=d.weekday())  # Monday
    if granularity == "month":
        return date(d.year, d.month, 1)
    if granularity == "quarter":
        m = ((d.month - 1) // 3) * 3 + 1
        return date(d.year, m, 1)
    if granularity == "year":
        return date(d.year, 1, 1)
    return date(d.year, d.month, 1)


def _next_period(d: date, granularity: str) -> date:
    """Start of the next period after d (d must already be a period start)."""
    if granularity == "day":
        return d + timedelta(days=1)
    if granularity == "week":
        return d + timedelta(days=7)
    if granularity == "month":
        if d.month == 12:
            return date(d.year + 1, 1, 1)
        return date(d.year, d.month + 1, 1)
    if granularity == "quarter":
        m = d.month + 3
        y = d.year
        if m > 12:
            m -= 12
            y += 1
        return date(y, m, 1)
    if granularity == "year":
        return date(d.year + 1, 1, 1)
    return _next_period(d, "month")


def _period_label(d: date, granularity: str) -> str:
    """Label a period start date."""
    if granularity in ("day", "week"):
        return d.isoformat()
    if granularity == "month":
        return f"{d.year:04d}-{d.month:02d}"
    if granularity == "quarter":
        q = ((d.month - 1) // 3) + 1
        return f"{d.year:04d}-Q{q}"
    if granularity == "year":
        return f"{d.year:04d}"
    return f"{d.year:04d}-{d.month:02d}"


def _full_period_range(date_from: date, date_to: date, granularity: str) -> list[str]:
    """Generate all period labels covering [date_from, date_to]."""
    start = _period_start(date_from, granularity)
    end = _period_start(date_to, granularity)
    labels: list[str] = []
    cur = start
    # Safety cap to avoid infinite loops on bad input.
    for _ in range(20000):
        labels.append(_period_label(cur, granularity))
        if cur >= end:
            break
        cur = _next_period(cur, granularity)
    return labels


def _choose_granularity(date_from: date, date_to: date, requested: str) -> tuple[str, str | None]:
    """Auto-upgrade granularity when the range would produce too many points."""
    granularity = requested if requested in ("day", "week", "month", "quarter", "year") else "month"
    note = None
    if granularity in ("day", "week"):
        points = len(_full_period_range(date_from, date_to, granularity))
        if points > _MAX_TREND_POINTS:
            # Pick a coarser grain that fits.
            for candidate in ("month", "quarter", "year"):
                if len(_full_period_range(date_from, date_to, candidate)) <= _MAX_TREND_POINTS:
                    note = f"Granularity auto-adjusted from {granularity} to {candidate} to keep the trend readable ({points} {granularity} points)."
                    granularity = candidate
                    break
            else:
                granularity = "year"
                note = f"Granularity auto-adjusted from {requested} to year to keep the trend readable."
    return granularity, note


def _zero_kpis() -> dict[str, Any]:
    return {
        "revenue": 0.0,
        "orders": 0,
        "units": 0,
        "aov": 0.0,
        "profit": 0.0,
        "margin": 0.0,
        "customers": 0,
        "discount_rate": 0.0,
        "deltas": {
            "revenue": None,
            "orders": None,
            "units": None,
            "aov": None,
            "profit": None,
            "margin": None,
        },
    }


def _orders_count(df: pd.DataFrame) -> int:
    if df.empty:
        return 0
    if "order_id" in df.columns and df["order_id"].astype(str).str.strip().ne("").any():
        return int(df.loc[df["order_id"].astype(str).str.strip().ne(""), "order_id"].nunique())
    return int(len(df))


def _customers_count(df: pd.DataFrame) -> int:
    if df.empty:
        return 0
    if "customer_id" in df.columns and df["customer_id"].astype(str).str.strip().ne("").any():
        return int(df.loc[df["customer_id"].astype(str).str.strip().ne(""), "customer_id"].nunique())
    if "customer_name" in df.columns and df["customer_name"].astype(str).str.strip().ne("").any():
        return int(df.loc[df["customer_name"].astype(str).str.strip().ne(""), "customer_name"].nunique())
    return 0


def _compute_kpis(df: pd.DataFrame) -> dict[str, Any]:
    """Compute KPI block (without deltas) for a dataframe."""
    if df.empty:
        k = _zero_kpis()
        k.pop("deltas")
        return k

    revenue = _clean_number(df["revenue"].sum(), decimals=2)
    profit = _clean_number(df["profit"].sum(), decimals=2) if "profit" in df.columns else 0.0
    units = _clean_int(df["quantity"].sum()) if "quantity" in df.columns else int(len(df))
    orders = _orders_count(df)
    customers = _customers_count(df)
    aov = _clean_number(revenue / orders, decimals=2) if orders > 0 else 0.0
    margin = _clean_number(profit / revenue, decimals=4) if revenue != 0 else 0.0

    # Revenue-weighted mean discount.
    if "discount" in df.columns and revenue > 0:
        disc = pd.to_numeric(df["discount"], errors="coerce").fillna(0.0)
        rev = pd.to_numeric(df["revenue"], errors="coerce").fillna(0.0)
        weighted = float((disc * rev).sum())
        discount_rate = _clean_number(weighted / float(rev.sum()), decimals=4) if float(rev.sum()) != 0 else 0.0
    else:
        discount_rate = 0.0

    return {
        "revenue": revenue,
        "orders": orders,
        "units": units,
        "aov": aov,
        "profit": profit,
        "margin": margin,
        "customers": customers,
        "discount_rate": discount_rate,
    }


def _pct_change(current: float, previous: float) -> float | None:
    """Percent change from previous to current; None when previous is 0/empty."""
    if previous == 0:
        return None
    return round(((current - previous) / abs(previous)) * 100.0, 2)


def _compute_deltas(current: dict[str, Any], previous: dict[str, Any], *, previous_empty: bool) -> dict[str, Any]:
    """Compute deltas vs previous window."""
    if previous_empty:
        return {
            "revenue": None,
            "orders": None,
            "units": None,
            "aov": None,
            "profit": None,
            "margin": None,
        }
    # Margin delta is percentage points (not % change).
    margin_delta = None
    if not previous_empty:
        margin_delta = round((float(current.get("margin", 0.0)) - float(previous.get("margin", 0.0))) * 100.0, 2)

    return {
        "revenue": _pct_change(float(current.get("revenue", 0.0)), float(previous.get("revenue", 0.0))),
        "orders": _pct_change(float(current.get("orders", 0)), float(previous.get("orders", 0))),
        "units": _pct_change(float(current.get("units", 0)), float(previous.get("units", 0))),
        "aov": _pct_change(float(current.get("aov", 0.0)), float(previous.get("aov", 0.0))),
        "profit": _pct_change(float(current.get("profit", 0.0)), float(previous.get("profit", 0.0))),
        "margin": margin_delta,
    }


def _aggregate_trend(df: pd.DataFrame, date_from: date, date_to: date, granularity: str) -> list[dict[str, Any]]:
    """Aggregate trend by period, zero-filled across the full range."""
    labels = _full_period_range(date_from, date_to, granularity)
    base = {label: {"period": label, "revenue": 0.0, "orders": 0, "profit": 0.0} for label in labels}

    if df.empty:
        return list(base.values())

    work = df.copy()
    work["period"] = _period_series(pd.to_datetime(work["order_date"], errors="coerce"), granularity)
    # Drop rows without a valid period.
    work = work[work["period"].notna() & (work["period"].astype(str) != "NaT")]

    if work.empty:
        return list(base.values())

    has_order = "order_id" in work.columns and work["order_id"].astype(str).str.strip().ne("").any()
    grouped = work.groupby("period", dropna=False)
    for period, g in grouped:
        key = str(period)
        if key not in base:
            # Out of range but keep it (shouldn't happen given filter); include to be safe.
            base[key] = {"period": key, "revenue": 0.0, "orders": 0, "profit": 0.0}
        revenue = _clean_number(g["revenue"].sum(), decimals=2)
        profit = _clean_number(g["profit"].sum(), decimals=2) if "profit" in g.columns else 0.0
        if has_order:
            orders = int(g.loc[g["order_id"].astype(str).str.strip().ne(""), "order_id"].nunique())
        else:
            orders = int(len(g))
        base[key] = {
            "period": key,
            "revenue": revenue,
            "orders": orders,
            "profit": profit,
        }

    # Return in chronological order of labels first, then any extras sorted.
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for label in labels:
        ordered.append(base[label])
        seen.add(label)
    for key in sorted(k for k in base.keys() if k not in seen):
        ordered.append(base[key])
    return ordered


def _share(value: float, total: float) -> float:
    if total == 0:
        return 0.0
    return _clean_number(value / total, decimals=4)


def _top_products(df: pd.DataFrame, total_revenue: float) -> list[dict[str, Any]]:
    """Top N products by revenue."""
    if df.empty:
        return []
    has_order = "order_id" in df.columns and df["order_id"].astype(str).str.strip().ne("").any()
    g = df.groupby("product", dropna=False)
    rows: list[dict[str, Any]] = []
    for product, grp in g:
        revenue = _clean_number(grp["revenue"].sum(), decimals=2)
        profit = _clean_number(grp["profit"].sum(), decimals=2) if "profit" in grp.columns else 0.0
        units = _clean_int(grp["quantity"].sum()) if "quantity" in grp.columns else int(len(grp))
        orders = int(grp.loc[grp["order_id"].astype(str).str.strip().ne(""), "order_id"].nunique()) if has_order else int(len(grp))
        margin = _clean_number(profit / revenue, decimals=4) if revenue != 0 else 0.0
        rows.append({
            "product": str(product) if str(product).strip() else "Unknown",
            "revenue": revenue,
            "units": units,
            "orders": orders,
            "profit": profit,
            "margin": margin,
            "share": _share(revenue, total_revenue),
        })
    rows.sort(key=lambda r: (-r["revenue"], r["product"]))
    return rows[:_TOP_PRODUCTS]


def _breakdown(df: pd.DataFrame, column: str, total_revenue: float) -> list[dict[str, Any]]:
    """Full breakdown by a dimension, sorted by revenue desc, capped."""
    if df.empty or column not in df.columns:
        return []
    has_order = "order_id" in df.columns and df["order_id"].astype(str).str.strip().ne("").any()
    g = df.groupby(column, dropna=False)
    rows: list[dict[str, Any]] = []
    for label, grp in g:
        revenue = _clean_number(grp["revenue"].sum(), decimals=2)
        units = _clean_int(grp["quantity"].sum()) if "quantity" in grp.columns else int(len(grp))
        orders = int(grp.loc[grp["order_id"].astype(str).str.strip().ne(""), "order_id"].nunique()) if has_order else int(len(grp))
        name = str(label).strip() if label is not None else ""
        rows.append({
            "label": name if name else "Unspecified",
            "revenue": revenue,
            "orders": orders,
            "units": units,
            "share": _share(revenue, total_revenue),
        })
    rows.sort(key=lambda r: (-r["revenue"], r["label"]))

    if len(rows) > _BREAKDOWN_CAP:
        head = rows[: _BREAKDOWN_CAP - 1]
        tail = rows[_BREAKDOWN_CAP - 1 :]
        other = {
            "label": "Other",
            "revenue": _clean_number(sum(r["revenue"] for r in tail), decimals=2),
            "orders": int(sum(r["orders"] for r in tail)),
            "units": int(sum(r["units"] for r in tail)),
            "share": _clean_number(sum(r["share"] for r in tail), decimals=4),
        }
        rows = head + [other]
        # Re-normalize shares to sum to 1.0 across returned rows (floating drift).
        share_sum = sum(r["share"] for r in rows)
        if share_sum > 0 and abs(share_sum - 1.0) > 0.0001:
            # Adjust the largest row's share to make sum exactly 1.0 when reasonable.
            diff = round(1.0 - share_sum, 4)
            rows[0]["share"] = _clean_number(rows[0]["share"] + diff, decimals=4)
    return rows


def _weekday_breakdown(df: pd.DataFrame) -> list[dict[str, Any]]:
    """Always 7 rows Mon..Sun."""
    template = {name: {"label": name, "revenue": 0.0, "orders": 0} for name in _WEEKDAY_NAMES}
    if df.empty:
        return list(template.values())
    has_order = "order_id" in df.columns and df["order_id"].astype(str).str.strip().ne("").any()
    work = df.copy()
    work["_weekday"] = pd.to_datetime(work["order_date"], errors="coerce").dt.day_name().str[:3]
    for name, grp in work.groupby("_weekday"):
        key = str(name)
        if key not in template:
            continue
        revenue = _clean_number(grp["revenue"].sum(), decimals=2)
        orders = int(grp.loc[grp["order_id"].astype(str).str.strip().ne(""), "order_id"].nunique()) if has_order else int(len(grp))
        template[key] = {"label": key, "revenue": revenue, "orders": orders}
    return [template[name] for name in _WEEKDAY_NAMES]


def _pareto(df: pd.DataFrame, total_revenue: float) -> list[dict[str, Any]]:
    """Top products by revenue with cumulative share of filtered total."""
    if df.empty or total_revenue == 0:
        # still return top products by revenue if any (revenue may be 0)
        if df.empty:
            return []
    rows: list[dict[str, Any]] = []
    g = df.groupby("product", dropna=False)
    for product, grp in g:
        revenue = _clean_number(grp["revenue"].sum(), decimals=2)
        rows.append({"product": str(product) if str(product).strip() else "Unknown", "revenue": revenue})
    rows.sort(key=lambda r: (-r["revenue"], r["product"]))
    rows = rows[:_PARETO_PRODUCTS]
    running = 0.0
    denom = total_revenue if total_revenue != 0 else sum(r["revenue"] for r in rows)
    out: list[dict[str, Any]] = []
    for r in rows:
        running += r["revenue"]
        cum = _clean_number(running / denom, decimals=4) if denom != 0 else 0.0
        out.append({"product": r["product"], "revenue": r["revenue"], "cumulative_pct": cum})
    # If we included all revenue (denom == total_revenue and we took top N only), cumulative may be < 1.
    # Contract states "cumulative_pct (0..1 across the FILTERED total revenue)"; top 15 may not reach 1.0. That's fine.
    return out


def _heatmap(df: pd.DataFrame, date_from: date, date_to: date, granularity: str) -> dict[str, Any]:
    """Revenue heatmap: top categories (y) x last 12 periods (x)."""
    # Determine period labels for the x axis (last 12 covering the range end).
    # Use the (possibly auto-adjusted) granularity passed in.
    all_periods = _full_period_range(date_from, date_to, granularity)
    x_labels = all_periods[-_HEATMAP_PERIODS:] if len(all_periods) > _HEATMAP_PERIODS else all_periods

    if df.empty:
        return {"x": x_labels, "y": [], "data": []}

    work = df.copy()
    work["period"] = _period_series(pd.to_datetime(work["order_date"], errors="coerce"), granularity)
    work["category"] = work["category"].fillna("Uncategorised").astype(str) if "category" in work.columns else "Uncategorised"

    cat_totals = work.groupby("category")["revenue"].sum().sort_values(ascending=False)
    y_labels = [str(c) for c in cat_totals.head(_HEATMAP_CATEGORIES).index.tolist()]

    if not y_labels or not x_labels:
        return {"x": x_labels, "y": y_labels, "data": []}

    # Build lookup.
    subset = work[work["category"].isin(y_labels) & work["period"].isin(x_labels)]
    pivot = subset.groupby(["period", "category"], dropna=False)["revenue"].sum()

    data: list[list[Any]] = []
    x_index = {label: i for i, label in enumerate(x_labels)}
    y_index = {label: i for i, label in enumerate(y_labels)}
    for (period, category), revenue in pivot.items():
        p = str(period)
        c = str(category)
        if p in x_index and c in y_index:
            data.append([x_index[p], y_index[c], _clean_number(revenue, decimals=2)])

    # Include explicit zeros? "dense ... including zeros" per contract/instructions.
    # Fill missing cells with zeros for density.
    seen = {(cell[0], cell[1]) for cell in data}
    for xi in range(len(x_labels)):
        for yi in range(len(y_labels)):
            if (xi, yi) not in seen:
                data.append([xi, yi, 0.0])
    data.sort(key=lambda cell: (cell[0], cell[1]))
    return {"x": x_labels, "y": y_labels, "data": data}


def _format_money_compact(amount: float, currency: str) -> str:
    """Human-friendly money string for insights (₹/cr/lakh/k)."""
    sign = "-" if amount < 0 else ""
    n = abs(float(amount))
    sym = "₹" if currency.upper() in ("INR", "RS", "₹") else f"{currency.upper()} "
    if currency.upper() in ("INR", "RS", "₹"):
        if n >= 1e7:
            return f"{sign}{sym}{n / 1e7:.2f} cr"
        if n >= 1e5:
            return f"{sign}{sym}{n / 1e5:.2f} lakh"
        if n >= 1e3:
            return f"{sign}{sym}{n / 1e3:.1f}k"
        return f"{sign}{sym}{n:,.0f}"
    # Generic
    if n >= 1e9:
        return f"{sign}{sym}{n / 1e9:.2f}B"
    if n >= 1e6:
        return f"{sign}{sym}{n / 1e6:.2f}M"
    if n >= 1e3:
        return f"{sign}{sym}{n / 1e3:.1f}k"
    return f"{sign}{sym}{n:,.0f}"


def _fmt_pct(value: float, decimals: int = 1) -> str:
    return f"{value * 100:.{decimals}f}%"


def _fmt_pp(value: float, decimals: int = 1) -> str:
    # value is fraction points delta (e.g. 0.012 => 1.2 pp)
    return f"{value * 100:.{decimals}f} pp"


def _build_insights(
    df: pd.DataFrame,
    kpis: dict[str, Any],
    trend: list[dict[str, Any]],
    top_products: list[dict[str, Any]],
    regions: list[dict[str, Any]],
    weekday: list[dict[str, Any]],
    currency: str,
) -> list[dict[str, str]]:
    """Build 4-6 deterministic insights from the filtered data."""
    insights: list[dict[str, str]] = []
    total_revenue = float(kpis.get("revenue", 0.0) or 0.0)
    total_profit = float(kpis.get("profit", 0.0) or 0.0)

    # 1) Momentum: last vs prior period.
    non_empty_trend = [p for p in trend if (p.get("revenue", 0) or p.get("orders", 0) or p.get("profit", 0))]
    if len(non_empty_trend) >= 2:
        last = non_empty_trend[-1]
        prev = non_empty_trend[-2]
        last_rev = float(last.get("revenue", 0.0) or 0.0)
        prev_rev = float(prev.get("revenue", 0.0) or 0.0)
        if prev_rev == 0:
            if last_rev > 0:
                insights.append({
                    "tone": "good",
                    "title": "Momentum building",
                    "body": f"Revenue moved from {_format_money_compact(prev_rev, currency)} in {prev['period']} to {_format_money_compact(last_rev, currency)} in {last['period']} (no prior-period baseline).",
                })
            else:
                insights.append({
                    "tone": "info",
                    "title": "Momentum flat",
                    "body": f"Both {prev['period']} and {last['period']} recorded no revenue in the selected window.",
                })
        else:
            change = ((last_rev - prev_rev) / abs(prev_rev))
            pct = change * 100
            tone = "good" if change >= 0.02 else "bad" if change <= -0.02 else "info"
            direction = "up" if pct >= 0 else "down"
            insights.append({
                "tone": tone,
                "title": "Momentum " + ("up" if pct >= 0 else "down"),
                "body": f"Revenue is {direction} {abs(pct):.1f}% vs the prior period ({_format_money_compact(last_rev, currency)} in {last['period']} vs {_format_money_compact(prev_rev, currency)} in {prev['period']}).",
            })
    elif len(non_empty_trend) == 1:
        only = non_empty_trend[0]
        insights.append({
            "tone": "info",
            "title": "Single-period view",
            "body": f"Only one period ({only['period']}) has data in this selection, so period-over-period momentum cannot be measured. Revenue: {_format_money_compact(float(only.get('revenue', 0.0)), currency)}.",
        })
    else:
        insights.append({
            "tone": "info",
            "title": "No trend data",
            "body": "No revenue was recorded in the selected window, so momentum cannot be measured.",
        })

    # 2) Best-selling product + share.
    if top_products:
        best = top_products[0]
        share = float(best.get("share", 0.0) or 0.0)
        insights.append({
            "tone": "good",
            "title": "Top product leads sales",
            "body": f"{best['product']} is the top seller with {_format_money_compact(float(best.get('revenue', 0.0)), currency)} revenue ({_fmt_pct(share)} of filtered sales, { _clean_int(best.get('units', 0)) } units).",
        })
    else:
        insights.append({
            "tone": "info",
            "title": "No product leader",
            "body": "No product sales are available for the selected filters.",
        })

    # 3) Concentration risk if top 3 > 60%.
    if top_products and total_revenue > 0:
        top3_share = sum(float(p.get("share", 0.0) or 0.0) for p in top_products[:3])
        if top3_share > 0.60:
            names = ", ".join(p["product"] for p in top_products[:3])
            insights.append({
                "tone": "warn",
                "title": "Revenue concentration risk",
                "body": f"The top 3 products ({names}) contribute {_fmt_pct(top3_share)} of revenue. Consider diversifying to reduce dependence on a few SKUs.",
            })
        else:
            insights.append({
                "tone": "good",
                "title": "Revenue is diversified",
                "body": f"The top 3 products account for {_fmt_pct(top3_share)} of revenue, indicating a healthy spread across the catalogue.",
            })

    # 4) Discount leakage.
    discount_rate = float(kpis.get("discount_rate", 0.0) or 0.0)
    gross_before_discount = None
    if not df.empty and "discount" in df.columns and "revenue" in df.columns:
        rev = pd.to_numeric(df["revenue"], errors="coerce").fillna(0.0)
        disc = pd.to_numeric(df["discount"], errors="coerce").fillna(0.0).clip(lower=0.0, upper=0.99)
        # revenue is already net (per fixture and schema). Estimate gross = revenue / (1-discount) where discount < 1.
        denom = (1.0 - disc)
        gross = (rev / denom.replace(0, np.nan)).replace([np.inf, -np.inf], np.nan).fillna(rev)
        gross_total = float(gross.sum())
        net_total = float(rev.sum())
        leakage = max(gross_total - net_total, 0.0)
        gross_before_discount = gross_total
        if net_total > 0:
            tone = "warn" if discount_rate >= 0.08 else "info" if discount_rate > 0 else "good"
            insights.append({
                "tone": tone,
                "title": "Discount leakage",
                "body": f"Weighted discount rate is {_fmt_pct(discount_rate)}. Estimated discount given away: {_format_money_compact(leakage, currency)} (gross {_format_money_compact(gross_total, currency)} vs net {_format_money_compact(net_total, currency)}).",
            })
    if gross_before_discount is None:
        insights.append({
            "tone": "info",
            "title": "Discount leakage",
            "body": f"Weighted discount rate is {_fmt_pct(discount_rate)}. Discount leakage could not be fully estimated from the available columns.",
        })

    # 5) Strongest and weakest region.
    if regions:
        strongest = regions[0]
        weakest = regions[-1] if len(regions) > 1 else regions[0]
        if strongest["label"] == weakest["label"]:
            insights.append({
                "tone": "info",
                "title": "Regional performance",
                "body": f"{strongest['label']} is the only region in this selection with {_format_money_compact(float(strongest.get('revenue', 0.0)), currency)} revenue.",
            })
        else:
            gap = float(strongest.get("revenue", 0.0)) - float(weakest.get("revenue", 0.0))
            insights.append({
                "tone": "info",
                "title": "Regional spread",
                "body": f"Strongest region: {strongest['label']} ({_format_money_compact(float(strongest.get('revenue', 0.0)), currency)}). Weakest: {weakest['label']} ({_format_money_compact(float(weakest.get('revenue', 0.0)), currency)}). Gap: {_format_money_compact(gap, currency)}.",
            })

    # 6) Best weekday.
    if weekday:
        best_day = max(weekday, key=lambda r: (float(r.get("revenue", 0.0)), int(r.get("orders", 0))))
        worst_day = min(weekday, key=lambda r: (float(r.get("revenue", 0.0)), int(r.get("orders", 0))))
        if float(best_day.get("revenue", 0.0)) == 0 and float(worst_day.get("revenue", 0.0)) == 0:
            insights.append({
                "tone": "info",
                "title": "Weekday pattern",
                "body": "No weekday revenue pattern is available for the selected filters.",
            })
        else:
            insights.append({
                "tone": "info",
                "title": "Best weekday",
                "body": f"{best_day['label']} is the strongest day ({_format_money_compact(float(best_day.get('revenue', 0.0)), currency)} revenue, {int(best_day.get('orders', 0))} orders). {worst_day['label']} is the softest ({_format_money_compact(float(worst_day.get('revenue', 0.0)), currency)}).",
            })

    # Ensure 4-6 insights.
    if len(insights) < 4:
        insights.append({
            "tone": "info",
            "title": "Filter scope",
            "body": f"Showing { _clean_int(kpis.get('orders', 0)) } orders and {_format_money_compact(total_revenue, currency)} revenue for the current filters.",
        })
    return insights[:6]


def _build_table(df: pd.DataFrame, total: int) -> dict[str, Any]:
    """Build the table block (first 200 rows, date desc)."""
    columns = list(TABLE_COLUMNS)
    if df.empty:
        return {"columns": columns, "rows": [], "total": total}

    work = df.copy()
    if "order_date" in work.columns:
        work = work.sort_values(by=["order_date"], ascending=[False], kind="mergesort")
    # Ensure columns exist.
    for col in columns:
        if col not in work.columns:
            work[col] = None
    work = work.head(TABLE_ROWS)

    rows: list[list[Any]] = []
    for _, row in work.iterrows():
        out_row: list[Any] = []
        for col in columns:
            val = row.get(col)
            if col == "order_date":
                if pd.isna(val):
                    out_row.append(None)
                elif isinstance(val, pd.Timestamp):
                    out_row.append(val.date().isoformat())
                else:
                    # Try to normalise
                    try:
                        out_row.append(pd.to_datetime(val).date().isoformat())
                    except Exception:
                        out_row.append(str(val)[:10] if val is not None else None)
            elif col in ("revenue", "profit", "unit_price", "cost", "discount"):
                out_row.append(_clean_number(val, decimals=2))
            elif col in ("quantity",):
                out_row.append(_clean_int(val))
            else:
                if val is None or (isinstance(val, float) and math.isnan(val)):
                    out_row.append(None)
                else:
                    try:
                        if pd.isna(val):
                            out_row.append(None)
                            continue
                    except Exception:
                        pass
                    out_row.append(str(val))
        rows.append(_json_safe(out_row))

    return {"columns": columns, "rows": rows, "total": int(total)}


def _previous_window(date_from: date, date_to: date) -> tuple[date, date]:
    """Return the immediately preceding window of identical length (inclusive)."""
    days = (date_to - date_from).days + 1
    prev_to = date_from - timedelta(days=1)
    prev_from = prev_to - timedelta(days=days - 1)
    return prev_from, prev_to


def query_dataset(dataset_id: str, req: QueryRequest) -> dict:
    """Return the full dashboard payload for a dataset + filter selection.

    Raises:
        IngestError: when the dataset id is unknown.
        ValueError: when inputs are invalid.
    """
    meta = _resolve_dataset(dataset_id)
    currency = str(meta.get("currency") or "INR")

    # Resolve date range defaults.
    meta_min = _parse_date(meta.get("date_min"))
    meta_max = _parse_date(meta.get("date_max"))

    req_date_from = _parse_date(req.date_from)
    req_date_to = _parse_date(req.date_to)

    # Default to dataset bounds when absent.
    date_from = req_date_from or meta_min
    date_to = req_date_to or meta_max

    # If metadata has no dates (empty dataset), fall back safely.
    if date_from is None and date_to is None:
        today = date.today()
        date_from = today.replace(day=1)
        date_to = today
    elif date_from is None:
        date_from = date_to  # type: ignore[assignment]
    elif date_to is None:
        date_to = date_from

    if date_from > date_to:
        date_from, date_to = date_to, date_from

    requested_granularity = (req.granularity or "month").lower()
    if requested_granularity not in ("day", "week", "month", "quarter", "year"):
        requested_granularity = "month"
    granularity, gran_note = _choose_granularity(date_from, date_to, requested_granularity)

    where, params = _build_where(meta, req, date_from=date_from, date_to=date_to)
    df = _read_df(meta, where, params)
    # Add derived columns (month/weekday/period use actual granularity).
    df = _add_derived(df, granularity)

    total_revenue = _clean_number(df["revenue"].sum(), decimals=2) if not df.empty and "revenue" in df.columns else 0.0

    # KPIs.
    kpis = _compute_kpis(df)

    # Previous window deltas (same non-date filters).
    prev_from, prev_to = _previous_window(date_from, date_to)
    prev_where, prev_params = _build_where(meta, req, date_from=prev_from, date_to=prev_to)
    prev_df = _read_df(meta, prev_where, prev_params)
    prev_kpis = _compute_kpis(prev_df)
    kpis["deltas"] = _compute_deltas(kpis, prev_kpis, previous_empty=prev_df.empty)

    trend = _aggregate_trend(df, date_from, date_to, granularity)
    top_products = _top_products(df, total_revenue)
    categories = _breakdown(df, "category", total_revenue)
    regions = _breakdown(df, "region", total_revenue)
    channels = _breakdown(df, "channel", total_revenue)
    segments = _breakdown(df, "segment", total_revenue)
    weekday = _weekday_breakdown(df)
    pareto = _pareto(df, total_revenue)
    heatmap = _heatmap(df, date_from, date_to, granularity)
    insights = _build_insights(df, kpis, trend, top_products, regions, weekday, currency)
    table = _build_table(df, total=len(df))

    filters_echo: dict[str, Any] = {
        "date_from": _iso(date_from),
        "date_to": _iso(date_to),
        "granularity": granularity,
        "requested_granularity": requested_granularity,
        "regions": list(req.regions),
        "categories": list(req.categories),
        "channels": list(req.channels),
        "segments": list(req.segments),
        "products": list(req.products),
        "search": req.search or "",
    }
    if gran_note:
        filters_echo["note"] = gran_note

    payload = {
        "row_count": int(len(df)),
        "filters": filters_echo,
        "kpis": kpis,
        "trend": trend,
        "top_products": top_products,
        "categories": categories,
        "regions": regions,
        "channels": channels,
        "segments": segments,
        "weekday": weekday,
        "pareto": pareto,
        "heatmap": heatmap,
        "insights": insights,
        "table": table,
    }

    payload = _json_safe(payload)
    # Validate against the contract model to catch drift early.
    QueryResponse.model_validate(payload)
    return payload


def export_rows(dataset_id: str, req: QueryRequest) -> tuple[list[str], list[list]]:
    """Return filtered rows for CSV export.

    Returns:
        (columns, rows) where columns is TABLE_COLUMNS and rows are up to 100000
        records ordered by order_date desc.
    """
    meta = _resolve_dataset(dataset_id)
    meta_min = _parse_date(meta.get("date_min"))
    meta_max = _parse_date(meta.get("date_max"))

    req_date_from = _parse_date(req.date_from)
    req_date_to = _parse_date(req.date_to)
    date_from = req_date_from or meta_min
    date_to = req_date_to or meta_max
    if date_from is None and date_to is None:
        today = date.today()
        date_from = today.replace(day=1)
        date_to = today
    elif date_from is None:
        date_from = date_to  # type: ignore[assignment]
    elif date_to is None:
        date_to = date_from
    if date_from > date_to:
        date_from, date_to = date_to, date_from

    where, params = _build_where(meta, req, date_from=date_from, date_to=date_to)
    table = meta["table_name"]
    columns = list(TABLE_COLUMNS)

    with get_conn() as conn:
        available = _safe_columns(conn, table)
        wanted = [c for c in columns if c in available]
        # Always select wanted columns; missing ones filled later.
        select_cols = wanted if wanted else ["rowid"]
        col_sql = ", ".join(f'"{c}"' for c in select_cols)
        sql = f'SELECT {col_sql} FROM "{table}"{where} ORDER BY order_date DESC LIMIT ?'
        rows_raw = conn.execute(sql, [*params, _EXPORT_LIMIT]).fetchall()

    data_rows: list[list[Any]] = []
    for r in rows_raw:
        row_dict = dict(r)
        out: list[Any] = []
        for col in columns:
            val = row_dict.get(col)
            if col == "order_date":
                if val is None:
                    out.append(None)
                else:
                    out.append(str(val)[:10])
            elif col in ("revenue", "profit", "unit_price", "cost", "discount"):
                out.append(_clean_number(val, decimals=2))
            elif col == "quantity":
                out.append(_clean_int(val))
            else:
                out.append("" if val is None else str(val))
        data_rows.append(_json_safe(out))

    return columns, data_rows
