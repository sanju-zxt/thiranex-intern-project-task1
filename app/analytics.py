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
        monday = dt - pd.to_timedelta(dt.dt.weekday % 7, unit="D")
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
